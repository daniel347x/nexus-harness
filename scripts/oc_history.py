#!/usr/bin/env python3
"""Permanent, reduced Claude/OpenCode history. Run through ``oc.sh history``.

Archiving sources are read-only; history_trim owns the shared trim and restore
operations. This module writes captured sessions, bodies and units together;
the trim module records observed pruning and restoration. The pane imports neither.
Maintenance and captures have separate admission locks on WSL. Per-session
publication locks keep capture writes out of a trim's verified removal closure;
a busy key is deferred without blocking the rest of the capture. Relay reference
extraction is reused within a prune only while each source file stays unchanged.
Optional trim-plan count retention belongs only to the plan writer, not to
conversation or operation-receipt retention. Automatic trimming is Dan's trim_enabled switch; manual prune
is the Manager's one-run act on Dan's word. The host owns forget and junk:
``junk`` asks the host to remove only its empty-sid row residue; it never
deletes a conversation or decides trim eligibility.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack, contextmanager, redirect_stdout
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
from functools import cache
import gzip
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import zlib

# The archiver's only persistent outputs are its configured data/logs, not
# import caches beside source files (also when launched outside the test env).
sys.dont_write_bytecode = True

import history_capture_units
import manager_session_ids
import oc_client
import oc_history_settings
import session_ids
from oc_claude_view import queued_message
import oc_seal_ledger
from claude_headless.catalog.rules import program_of as list_program, recency as list_recency  # the one copy (§3)
from claude_headless.settlement import owner_proved_gone
from oc_pins import SessionPins

PANE = Path(__file__).resolve().parents[1] / 'transcription-pane'
if str(PANE) not in sys.path:
    sys.path.insert(0, str(PANE))
from claude_reader import TurnLedger
from opencode_programs import opencode_row, _core, SESSION_ID

# ARCHIVE_VERSION 2: turns and tool stubs carry their native `id` (the ☆ item keys' message and call). ARCHIVE_VERSION 3
# keeps what V2 dropped: Claude messages delivered into a running turn (queued_command attachments) and OpenCode's
# end-of-turn marker (`end`) and notices (origin synthetic). An older row is copied again once (cheap_match), and
# valid_turns accepts every shape, so V1 and V2 bodies stay valid where no source is left.
# ARCHIVE_VERSION 4 adds each turn's persisted authorship (`author_kind`, a closed TURN_AUTHOR_KINDS value) and its
# offset-addressed `segments` (character ranges into the same `text`, never duplicated prose), so memory reads a
# turn's authorship instead of recomputing it; V1-V3 bodies are read and backfilled, never rewritten in place.
SCHEMA_VERSION, ARCHIVE_VERSION = 3, 4
NOTICE_LABEL = 1000                              # characters of an OpenCode notice History keeps: its wake label
# v3: one closed lowercase role vocabulary. An archived role is never the live host catalog's spelling ('Manager' is
# the live select's word, never a stored one); unknown live roles raise, unknown historical ones become 'utility'
# with their raw value kept in notes_json.legacy_role by the one-time migration.
ARCHIVE_ROLES: tuple[str, ...] = ('manager', 'conductor', 'worker', 'helper', 'seat', 'base', 'subagent', 'standing',
                                  'desk', 'proxy', 'utility')
ROLE_ALIASES: dict[str, str] = {'manager_fork': 'worker', 'conductor_fork': 'conductor', 'seat_fork': 'seat',
                                'warm': 'base', 'desk_report': 'desk', 'claim-writer': 'utility',
                                'engine-daily': 'utility', 'boom': 'utility', 'finder': 'utility', 'probe': 'utility'}
# The mailbox's one closed author vocabulary plus the agent's own turns: loaded from its one config source, never a
# second copy. `assistant` is History's own name for the agent side of a turn, not a mailbox author.
_ACTORS_PATH = Path(__file__).resolve().parents[1] / 'config' / 'actors.toml'
TURN_AUTHOR_KINDS: tuple[str, ...] = tuple(
    tomllib.loads(_ACTORS_PATH.read_text(encoding='utf-8'))['author_kinds']['values']) + ('assistant',)
SEGMENT_KINDS = ('said', 'relayed', 'pasted', 'unsure', 'reply_prefix', 'reply_user', 'assistant')
SESSION_TYPES = (
    ('key', 'TEXT PRIMARY KEY NOT NULL'), ('unit_key', 'TEXT NOT NULL'),
    ('backend', "TEXT NOT NULL CHECK(backend IN ('claude','antigravity','opencode'))"),
    ('id', 'TEXT NOT NULL'),
    ('native_uuid', 'TEXT NOT NULL CHECK(length(native_uuid) > 0)'),
    ('program_core', 'TEXT'), ('parent_key', 'TEXT'), ('kind', 'TEXT NOT NULL'),
    ('role', "TEXT CHECK(role IS NULL OR role IN ('manager','conductor','worker','helper','seat','base','subagent',"
             "'standing','desk','proxy','utility'))"),
    ('title', 'TEXT'), ('chosen_name', 'TEXT'), ('socket', 'TEXT'),
    ('manager_session', 'TEXT'), ('cwd', 'TEXT'), ('created_at', 'INTEGER NOT NULL'),
    ('first_at', 'INTEGER'), ('last_at', 'INTEGER NOT NULL'), ('close_reason', 'TEXT'),
    ('outcome', 'TEXT'), ('cost_usd', 'REAL'), ('tokens_json', 'TEXT'),
    ('models_json', 'TEXT NOT NULL'), ('levels_json', 'TEXT NOT NULL'),
    ('turns', 'INTEGER NOT NULL'), ('turn_facts_json', 'TEXT NOT NULL'),
    ('telemetry_json', 'TEXT'), ('source_json', 'TEXT NOT NULL'), ('notes_json', 'TEXT'),
    ('raw_bytes', 'INTEGER NOT NULL'), ('witness', 'TEXT NOT NULL'),
    ('body_sha256', 'TEXT NOT NULL'), ('body_bytes', 'INTEGER NOT NULL'),
    ('archived_at', 'INTEGER NOT NULL'), ('pruned_at', 'INTEGER'), ('restored_at', 'INTEGER'),
    ('archive_version', 'INTEGER NOT NULL'),
    ('is_subagent', 'INTEGER NOT NULL DEFAULT 0 CHECK(is_subagent IN (0, 1))'),
    ('agent_id', 'TEXT CHECK(agent_id IS NULL OR (is_subagent = 1 AND length(agent_id) > 0))'),
    ('manager_ordinal', 'INTEGER CHECK(manager_ordinal IS NULL OR manager_ordinal >= 1)'),
    ('manager_sub_ordinal', "TEXT CHECK(manager_sub_ordinal IS NULL OR (manager_ordinal IS NOT NULL "
                            "AND length(manager_sub_ordinal) = 1 AND manager_sub_ordinal BETWEEN 'a' AND 'z'))"),
)
SESSION_COLUMNS = tuple(name for name, _ in SESSION_TYPES)
TURN_COLUMNS = ('key', 'seq', 'turn_id', 'role', 'ts', 'origin', 'author_kind', 'segments_json')
UNIT_COLUMNS = ('unit_key', 'kind', 'program_core', 'first_at', 'last_at', 'sessions',
                'cost_usd', 'backends_json', 'sealed_at', 'seal', 'telemetry_json', 'archived_at')
DDL = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS neon_inventory (
    execution_id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions ({','.join(n + ' ' + t for n, t in SESSION_TYPES)},
    UNIQUE(backend,id));
CREATE INDEX IF NOT EXISTS sessions_unit_last ON sessions(unit_key,last_at);
CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_core);
CREATE INDEX IF NOT EXISTS sessions_last ON sessions(last_at);
CREATE INDEX IF NOT EXISTS sessions_manager_ord ON sessions(manager_ordinal, manager_sub_ordinal)
    WHERE manager_ordinal IS NOT NULL;
CREATE TABLE IF NOT EXISTS bodies (key TEXT PRIMARY KEY REFERENCES sessions(key),
    codec TEXT NOT NULL CHECK(codec = 'zlib-json'), body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS units (unit_key TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL,
    program_core TEXT, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
    sessions INTEGER NOT NULL, cost_usd REAL, backends_json TEXT NOT NULL,
    sealed_at INTEGER, seal TEXT, telemetry_json TEXT, archived_at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS units_last ON units(last_at DESC,unit_key DESC);
CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY,
    version INTEGER NOT NULL, codec TEXT NOT NULL CHECK(codec = 'zlib-json'), body BLOB NOT NULL, sha256 TEXT NOT NULL);
"""
TURNS_DDL = """
CREATE TABLE IF NOT EXISTS session_turns (
    key TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK(seq >= 0),
    turn_id TEXT,
    role TEXT NOT NULL CHECK(role IN ('user','assistant')),
    ts INTEGER,
    origin TEXT,
    author_kind TEXT NOT NULL CHECK(author_kind IN (
        'dan','relayed_dan','agent_steer','desk_ruling','inbox_batch','system_notice',
        'opener','diagnostic','interrupt','recovery','manager_coordination',
        'unknown_legacy','assistant')),
    segments_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(segments_json)),
    PRIMARY KEY(key, seq));
CREATE INDEX IF NOT EXISTS session_turns_author ON session_turns(key, author_kind);
"""
DDL += TURNS_DDL


class ArchiveMigrationRequired(RuntimeError):
    """A read-only request met an archive older than this reader's schema (run the writer once to migrate)."""

# The compact copy's telemetry rows (usage_db_turns), beside the body: {stamp, turns, tool_calls} in the ledger's
# shape with epoch-ms clocks. A side table, so valid_turns, ARCHIVE_VERSION and the trim gate are untouched; an
# older reader ignores it, an older backup simply has none. No foreign key: nothing that deletes a session row
# (now or in a later archive design) is ever blocked by its copy; export joins it through sessions.
FACTS_COLUMNS = ('key', 'version', 'codec', 'body', 'sha256')
HOST_DB = Path.home() / '.local/state/opencode-companion/claude-headless/host.sqlite3'


def compact(value, *, sort_keys=False):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=sort_keys)


def now_ms():
    return int(time.time() * 1000)


def stamp_ms(value):
    """Claude ISO/seconds -> archive milliseconds, never OpenCode's already-ms clock."""
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000)
        except (ValueError, OverflowError):
            return None
    if type(value) in (int, float):
        return int(value * 1000)
    return None


# @beacon[
#   id=opc-history@normalize_role,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=The one role normalizer: closed lowercase ARCHIVE_ROLES, the fixed ROLE_ALIASES map, an empty role becoming subagent only for a subagent kind, and an unknown live role raising instead of coercing while the one-time migration keeps it as utility plus its raw value in notes_json.legacy_role.,
# ]
def normalize_role(raw, *, kind=None, migration=False):
    """``(canonical_role, legacy_note)``: ``legacy_note`` is the raw unknown historical role, else None."""
    if raw is None or str(raw).strip() == '':
        return ('subagent', None) if kind == 'subagent' else (None, None)
    low = str(raw).strip().lower()
    if low in ARCHIVE_ROLES:
        return (low, None)
    if low in ROLE_ALIASES:
        return (ROLE_ALIASES[low], None)
    if migration:
        return ('utility', str(raw))
    raise ValueError(f"unknown archive role: {raw!r}")


def _session_ref(row, *, migration):
    """The row's ``session_ids.SessionRef``; a live row must parse, a migrated one may fall back to its key."""
    try:
        return session_ids.parse_session_id(row.get('id'))
    except ValueError:
        if not migration:
            raise ValueError(f"{row.get('key')}: invalid session id {row.get('id')!r}") from None
    stripped = str(row.get('key') or '')
    for prefix in ('claude:', 'opencode:', 'antigravity:'):
        if stripped.startswith(prefix):
            stripped = stripped[len(prefix):]
            break
    try:
        return session_ids.parse_session_id(stripped)
    except ValueError:
        raise ValueError(f"{row.get('key')}: cannot backfill native_uuid") from None


def _notes_with_legacy(row, updates):
    """Preserve every existing notes_json key and add the migration's legacy readings beside them."""
    try:
        notes = json.loads(row.get('notes_json') or '{}')
        if not isinstance(notes, dict):
            notes = {'legacy_notes_json': notes}
    except (ValueError, TypeError, RecursionError):
        notes = {'legacy_notes_json': row.get('notes_json')}
    notes.update(updates)
    return compact(notes)


def _prepare_session_row(row, *, migration=False):
    """One v3 row from a live capture or a v1-v3 backup/migration image (identity, role, manager ordinals).

    Live writes never coerce: an unparseable session id or manager_session raises ``ValueError`` naming the row's
    key, before anything is written. The migration keeps what it cannot parse in ``notes_json`` and stores NULL.
    """
    out = dict(row)
    out['role'], legacy_role = normalize_role(out.get('role'), kind=out.get('kind'), migration=migration)
    if migration and isinstance(out.get('native_uuid'), str) and out['native_uuid']:
        try:
            ref = session_ids.parse_session_id(out.get('id'))   # only to read a Claude subagent id
        except ValueError:
            ref = None
    elif migration:
        ref = _session_ref(out, migration=True)
        out['native_uuid'] = ref.native_id
    else:
        ref = _session_ref(out, migration=False)
        out['native_uuid'] = ref.native_id
    out['is_subagent'] = 1 if (out.get('kind') == 'subagent' or out.get('is_subagent')) else 0
    if out['is_subagent'] == 0:
        out['agent_id'] = None
    elif not (isinstance(out.get('agent_id'), str) and out['agent_id']):
        agent = ref.agent_id if ref is not None else None
        if agent is None and out.get('backend') == 'claude':
            try:
                source = json.loads(out.get('source_json') or '{}')
            except (ValueError, TypeError, RecursionError):
                source = {}
            if isinstance(source, dict) and isinstance(source.get('agentId'), str) and source['agentId']:
                agent = source['agentId']
        out['agent_id'] = agent or None
    legacy_ms = None
    raw_ms = out.get('manager_session')
    if isinstance(raw_ms, str) and raw_ms.strip():
        try:
            msid = manager_session_ids.parse_manager_session(raw_ms, allow_bare=True)
        except ValueError:
            if not migration:
                raise
            out['manager_ordinal'] = None
            out['manager_sub_ordinal'] = None
            out['manager_session'] = None
            legacy_ms = raw_ms
        else:
            out['manager_ordinal'] = msid.ordinal
            out['manager_sub_ordinal'] = msid.sub_ordinal or None
            out['manager_session'] = manager_session_ids.format_manager_session(msid)
    elif out.get('manager_ordinal') is not None:
        out['manager_sub_ordinal'] = out.get('manager_sub_ordinal') or None
        out['manager_session'] = manager_session_ids.format_manager_session(
            out['manager_ordinal'], out['manager_sub_ordinal'] or '')
    else:
        out['manager_ordinal'] = None
        out['manager_sub_ordinal'] = None
        out['manager_session'] = None
    if legacy_role is not None or legacy_ms is not None:
        out['notes_json'] = _notes_with_legacy(out, {
            **({'legacy_role': legacy_role} if legacy_role is not None else {}),
            **({'legacy_manager_session': legacy_ms} if legacy_ms is not None else {})})
    return out


def _classifier():
    """``memory.l1_history``, imported once on first use (one classifier, no second regex set here)."""
    global _L1_HISTORY
    if _L1_HISTORY is None:
        from memory import l1_history
        _L1_HISTORY = l1_history
    return _L1_HISTORY


_L1_HISTORY = None


def _reply_spans(text):
    """``(start, end)`` of every unfenced Reply/plain section of ``text``, exactly as ``parse_replies`` splits them."""
    chunking = _classifier().chunking
    break_len, starts, fence, offset = len(_classifier().REPLY_BREAK), [0], None, 0
    for line in text.splitlines(keepends=True):
        if not fence and offset and text.endswith(_classifier().REPLY_BREAK, 0, offset):
            starts.append(offset)
        content = line.rstrip('\r\n')
        opening = chunking.FENCE_OPEN.match(content)
        if fence:
            closing = chunking.FENCE_CLOSE.match(content)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
        elif opening:
            fence = opening[1]
        offset += len(line)
    return [(start, (starts[n + 1] - break_len) if n + 1 < len(starts) else len(text))
            for n, start in enumerate(starts)]


def _paragraph_spans(text):
    """``(start, end)`` of each non-empty paragraph block; a fenced code block is one block."""
    chunking = _classifier().chunking
    spans, start, fence, offset = [], None, None, 0
    for line in text.splitlines(keepends=True):
        content = line.rstrip('\r\n')
        opening = chunking.FENCE_OPEN.match(content)
        if fence:
            closing = chunking.FENCE_CLOSE.match(content)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
        elif opening:
            fence = opening[1]
        blank = not content.strip()
        if start is None:
            if not blank:
                start = offset
        elif blank and not fence:
            spans.append((start, offset))
            start = None
        offset += len(line)
    if start is not None:
        spans.append((start, offset))
    out = []
    for begin, end in spans:
        while end > begin and text[end - 1] in ' \t\r\n':
            end -= 1
        if end > begin:
            out.append((begin, end))
    return out


def _shifted(spans, offset):
    return [(start + offset, end + offset) for start, end in spans]


def _valid_segments(segments, length):
    """The exact segments_json item shape and its ordered, non-overlapping bounds inside one turn's text."""
    if not isinstance(segments, list):
        return False
    last = 0
    for segment in segments:
        if not isinstance(segment, dict) or set(segment) != {'kind', 'start', 'end', 'item_key'}:
            return False
        if segment['kind'] not in SEGMENT_KINDS:
            return False
        if type(segment['start']) is not int or type(segment['end']) is not int:
            return False
        if not last <= segment['start'] <= segment['end'] <= length:
            return False
        if segment['item_key'] is not None and not isinstance(segment['item_key'], str):
            return False
        last = segment['end']
    return True


# @beacon[
#   id=opc-history@classify_turn_metadata,
#   slice_labels=opc-history,opc-stores,opc-memory,
#   kind=ast,
#   comment=The one turn classifier behind a V4 body's author_kind and offset-addressed session_turns segments: assistant turns are assistant; user turns delegate to memory.l1_history.classify_turn and map onto closed TURN_AUTHOR_KINDS and exact character ranges of said/relayed/pasted/unsure/reply-prefix/reply-user parts without duplicating prose.,
# ]
def classify_turn_metadata(turn, prev_assistant_text=''):
    """``(author_kind, segments)`` for one reduced turn; segments are ordered ranges into ``turn['text']``."""
    raw = str(turn.get('text') or '')
    if turn.get('role') == 'assistant':
        kind = 'assistant'
        segments = [{'kind': 'assistant', 'start': 0, 'end': len(raw), 'item_key': None}] if raw else []
        return kind, _checked_segments(segments, raw)
    l1 = _classifier()
    verdict = l1.classify_turn(turn, prev_assistant_text)
    if verdict.kind == 'drop':
        return _drop_author_kind(verdict.reason), []
    stripped = raw.strip()
    base = raw.find(stripped) if stripped else 0
    if verdict.kind == 'relayed':
        head = l1.LABEL_HEAD.match(stripped)
        body = stripped[head.end():] if head else stripped
        tail = l1.LABEL_TAIL.search(body)
        if tail:
            body = body[:tail.start()]
        addition = l1.ADDS.search(body)
        if addition:
            body = body[:addition.start()]
        start = base + (head.end() if head else 0) + (len(body) - len(body.lstrip()))
        end = start + len(verdict.text)
        if verdict.text and raw[start:end] != verdict.text:
            raise ValueError(f'relayed turn text is not at its computed offset: {start}-{end}')
        return 'relayed_dan', _checked_segments(
            [{'kind': 'relayed', 'start': start, 'end': end, 'item_key': None}]
            if verdict.text else [], raw)
    segments = []
    if verdict.reply_sections:
        replies = list(verdict.reply_sections)
        found = 0
        for section_start, section_end in _reply_spans(stripped):
            section = stripped[section_start:section_end]
            says = l1.USER_SAYS.search(section)
            if l1.REPLY.match(section):
                # parse_replies keeps one ReplySection per REPLY.match section, in this same source order.
                item_key = replies[found].item_key if found < len(replies) else None
                found += 1
                prefix = section[:says.end()] if says else section
                prefix_start = base + section_start + (len(prefix) - len(prefix.lstrip()))
                prefix_end = base + section_start + len(prefix.rstrip())
                if prefix_end > prefix_start:
                    segments.append({'kind': 'reply_prefix', 'start': prefix_start, 'end': prefix_end,
                                     'item_key': item_key})
                user = section[says.end():] if says else ''
                user_start = base + section_start + (says.end() if says else 0) + (len(user) - len(user.lstrip()))
                user_end = base + section_start + (says.end() if says else 0) + len(user.rstrip())
                if user_end > user_start:
                    segments.append({'kind': 'reply_user', 'start': user_start, 'end': user_end,
                                     'item_key': item_key})
                continue
            for start, end in _shifted(_paragraph_spans(section), base + section_start):
                segments.append({'kind': l1.paragraph_class(stripped[start - base:end - base]),
                                 'start': start, 'end': end, 'item_key': None})
    else:
        for start, end in _shifted(_paragraph_spans(stripped), base):
            segments.append({'kind': l1.paragraph_class(raw[start:end]), 'start': start, 'end': end,
                             'item_key': None})
    return 'dan', _checked_segments(segments, raw)


_DROP_AUTHOR_KINDS = {
    'head:opener': 'opener', 'head:batch': 'inbox_batch', 'head:desk': 'desk_ruling',
    'head:recovery': 'recovery', 'head:manager-coordination': 'manager_coordination',
    'head:strip': 'diagnostic', 'head:finish': 'diagnostic', 'head:send-record': 'diagnostic',
    'head:delivery-proof': 'diagnostic', 'tail:from': 'agent_steer', 'empty': 'dan',
}


def _drop_author_kind(reason):
    """The closed author kind for one L1 drop reason (every unlisted scripted head is a system notice)."""
    if reason in ('origin:interrupt', 'head:interrupt'):
        return 'interrupt'
    if reason.startswith('label:') or reason == 'tail:from':
        return 'agent_steer'
    return _DROP_AUTHOR_KINDS.get(reason, 'system_notice')


def _checked_segments(segments, raw):
    """Every generated segment must be inside the turn and ordered; an impossible range is a bug, never written."""
    if not _valid_segments(segments, len(raw)):
        raise ValueError(f"segment outside a turn: {segments!r}")
    return segments


def _migrate_archive(con, path):
    """Rebuild v2 ``sessions`` as v3 in one transaction: metadata only, zero ``bodies`` reads, atomic on failure."""
    columns = ', '.join(SESSION_COLUMNS)
    marks = ','.join('?' for _ in SESSION_COLUMNS)
    con.execute('PRAGMA foreign_keys=OFF')
    con.execute('PRAGMA legacy_alter_table=ON')
    con.execute('BEGIN IMMEDIATE')
    try:
        rows = [dict(row) for row in con.execute('SELECT * FROM sessions')]
        prepared = [_prepare_session_row(row, migration=True) for row in rows]
        con.execute(f'CREATE TABLE sessions_v3 ({",".join(n + " " + t for n, t in SESSION_TYPES)}, UNIQUE(backend,id))')
        con.executemany(f'INSERT INTO sessions_v3 ({columns}) VALUES ({marks})',
                        [tuple(row.get(name) for name in SESSION_COLUMNS) for row in prepared])
        con.execute('DROP TABLE sessions')
        con.execute('ALTER TABLE sessions_v3 RENAME TO sessions')
        for statement in (
                'CREATE INDEX IF NOT EXISTS sessions_unit_last ON sessions(unit_key,last_at)',
                'CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_core)',
                'CREATE INDEX IF NOT EXISTS sessions_last ON sessions(last_at)',
                'CREATE INDEX IF NOT EXISTS sessions_manager_ord ON sessions(manager_ordinal, manager_sub_ordinal) '
                'WHERE manager_ordinal IS NOT NULL'):
            con.execute(statement)
        for statement in TURNS_DDL.strip().rstrip(';').split(';'):
            if statement.strip():
                con.execute(statement.strip())
        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version',?)", (str(SCHEMA_VERSION),))
        con.execute("INSERT OR REPLACE INTO meta VALUES ('archive_version',?)", (str(ARCHIVE_VERSION),))
        con.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('created_at', str(now_ms())))
        con.commit()
    except BaseException:
        con.rollback()
        con.execute('PRAGMA legacy_alter_table=OFF')
        con.execute('PRAGMA foreign_keys=ON')
        raise
    con.execute('PRAGMA legacy_alter_table=OFF')
    con.execute('PRAGMA foreign_keys=ON')


# @beacon[
#   id=opc-history@open_archive,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=Sole opener for archive.sqlite3 (WAL, synchronous=FULL, schema v3 / V4): writer open creates DDL and runs metadata-only v2-to-v3 migration (_migrate_archive); readonly=True returns None if absent, enables 256 MiB mmap, and raises ArchiveMigrationRequired when schema_version < 3.,
# ]
def open_archive(path, *, readonly=False):
    """Open/migrate the writer schema, or read an existing archive without migration (absent = None).

    Read-only connections let SQLite map existing main-file pages on demand, avoiding a filesystem
    read per page on mounted drives. SQLite still reads committed WAL pages and owns snapshot isolation;
    this is a per-connection access path, not immutable mode, a body cache or a persistent setting.
    A reader never migrates: an older archive raises ArchiveMigrationRequired (the writer's one fast
    metadata-only transaction is ``oc.sh history migrate``).
    """
    path = Path(path) if str(path) != ':memory:' else ':memory:'
    if readonly:
        if not path.exists():
            return None
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, isolation_level=None)
        con.execute('PRAGMA mmap_size=268435456')
        con.execute('PRAGMA busy_timeout=10000')
        con.row_factory = sqlite3.Row
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        version = int(meta_get(con, 'schema_version') or 0) if 'meta' in tables else 0
        if version < SCHEMA_VERSION:
            con.close()
            raise ArchiveMigrationRequired(
                f"{path}: schema_version < {SCHEMA_VERSION}; run `oc.sh history migrate` first.")
        return con
    if path != ':memory:':
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
    con = sqlite3.connect(str(path), isolation_level=None, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=10000')
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA synchronous=FULL')
    con.execute('PRAGMA foreign_keys=ON')
    try:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        version = int(meta_get(con, 'schema_version') or 0) if 'meta' in tables else 0
        if 'sessions' in tables and version < SCHEMA_VERSION:
            _migrate_archive(con, path)
        con.executescript('BEGIN IMMEDIATE;\n' + DDL)
        if 'restored_at' not in {r[1] for r in con.execute('PRAGMA table_info(sessions)')}:
            con.execute('ALTER TABLE sessions ADD COLUMN restored_at INTEGER')
        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version',?)", (str(SCHEMA_VERSION),))
        for key, value in (('schema_version', SCHEMA_VERSION), ('archive_version', ARCHIVE_VERSION),
                           ('created_at', now_ms())):
            con.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', (key, str(value)))
        con.commit()
    except BaseException:
        con.rollback()
        con.close()
        raise
    if path != ':memory:':
        os.chmod(path, 0o600)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=10000')
    return con


def meta_get(con, key):
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone() if con else None
    return row[0] if row else None


def meta_set(con, key, value):
    con.execute('INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (key, str(value)))


class IncompleteTranscript(ValueError):
    """The writer has not finished the last JSONL record; take it on the next run."""


def transcript_records(path):
    """Stream records and parse failures, with no line/size cap or on-disk parse cache."""
    with Path(path).open('rb') as source:
        for line in source:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    record = None
            except (ValueError, UnicodeError, RecursionError):
                if not line.endswith(b'\n'):
                    raise IncompleteTranscript('incomplete-last-line') from None
                record = None
            yield line, record


# @beacon[
#   id=opc-history@claude_transcript_witness,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sole transcript witness: inode size mtime_ns and last parseable record UUID in canonical sorted JSON; verification scans the whole file while archiving may pass its same-scan snapshot. An incomplete final JSONL record waits for the next sweep.,
# ]
def claude_transcript_witness(path, *, snapshot=None):
    if snapshot is None:
        stat = Path(path).stat()
        last_uuid = None
        for _line, record in transcript_records(path):
            if record and isinstance(record.get('uuid'), str):
                last_uuid = record['uuid']
    else:
        stat, last_uuid = snapshot
    return compact({'ino': stat.st_ino, 'kind': 'claude-transcript', 'last_uuid': last_uuid,
                    'mtime_ns': stat.st_mtime_ns, 'size': stat.st_size}, sort_keys=True)


# @beacon[
#   id=opc-history@claude_record_witness,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sole witness for a host launch with no transcript: generation state and the host's own list_recency clock, without copying the host's attribution or recency rules.,
# ]
def claude_record_witness(record):
    return compact({'kind': 'claude-record', 'generation': record.get('generation'),
                    'last_activity_at': list_recency(record), 'state': record.get('state')}, sort_keys=True)


# @beacon[
#   id=opc-history@opencode_witness,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sole OpenCode witness: all-message count plus updated and idle clocks from info read BEFORE messages; the idle marker detects assistant rewrites at a turn's end.,
# ]
def opencode_witness(info, messages):
    times = info.get('time') or {}
    return compact({'kind': 'opencode-session', 'messages': len(messages),
                    'time_idle': times.get('idle'), 'time_updated': times.get('updated')}, sort_keys=True)


@dataclass
class Reduced:
    turns: list = field(default_factory=list)
    created_at: int | None = None
    last_at: int | None = None
    cost: float | None = None
    tokens: dict | None = None
    cwd: str | None = None
    facts: dict = field(default_factory=dict)
    notes: dict = field(default_factory=lambda: {'unparsable_lines': 0, 'unknown_record_types': {}})
    witness: str = ''
    raw_bytes: int = 0
    fork: bool = False
    compact: dict | None = None   # the compact copy's telemetry rows (compact_facts), kept in `facts`


def turn(role, ts, text, ident=None):
    """One archived turn; `id` (V2) is its native message identity when the source has one."""
    value = {'seq': 0, 'role': role, 'ts': ts, 'text': text}
    if native_id(ident):
        value['id'] = ident
    return value


def add_turn(reduced, value):
    value['seq'] = len(reduced.turns)
    reduced.turns.append(value)


# @beacon[
#   id=opc-history@reduce_antigravity,
#   slice_labels=opc-history,opc-memory,opc-host-callers,
#   kind=ast,
#   comment=Shared History and memory reducer reads the pure disk-backed Neon adapter and read-only Send attribution; exact native UUID5 identities and complete-line prefix witnesses no longer depend on card publication or host events and receipt IPC.,
# ]
def reduce_antigravity(call, execution_id, *, record=None, page_size=200,
                       host_db_path=None, runs_root=None, brain_root=None, room=None):
    """Reduce one complete on-disk prefix; ``call`` is retained only as a caller signature."""
    from adapters import agy_transcript
    record = record or {}
    snapshot = agy_transcript.read_session(execution_id, record=record, runs_root=runs_root,
                                           brain_root=brain_root, room=room)
    automated = agy_transcript.read_synthetic_steps(
        host_db_path or record.get('host_db') or agy_transcript.state_root() / 'host.sqlite3',
        snapshot['host_uuid'])
    reduced = Reduced(cwd=record.get('cwd'), created_at=stamp_ms(record.get('first_launched_at')),
                       last_at=stamp_ms(record.get('recency') or record.get('last_input_at') or
                                        record.get('updated_at') or record.get('first_launched_at')))
    for row in snapshot['rows']:
        if row.get('kind') not in ('user', 'assistant') or row.get('isMeta'):
            continue
        text = row.get('text') or ''
        if not text:
            continue
        ts = stamp_ms(row.get('time'))
        value = turn(row['kind'], ts, text, row['uuid'])
        if agy_transcript.synthetic(row, automated, single_brain=len(snapshot['sources']) == 1):
            value['origin'] = 'synthetic'
        if row['kind'] == 'assistant' and row.get('model'):
            value['model'] = row['model']
        add_turn(reduced, value)
        reduced.raw_bytes += row.get('textBytes') or len(text.encode('utf-8'))
        if ts is not None:
            reduced.created_at = min(reduced.created_at, ts) if reduced.created_at is not None else ts
            reduced.last_at = max(reduced.last_at, ts) if reduced.last_at is not None else ts
    reduced.facts = {'status': 'complete', 'source': 'complete on-disk native transcript prefix'}
    reduced.witness = compact({
        **snapshot['witness'],
        'automation': {key: sorted(values) for key, values in automated.items()},
    }, sort_keys=True)
    return reduced


# @beacon[
#   id=opc-history@antigravity_session,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Project one stored Neon execution into its permanent History identity and program or parent links, preserving native clocks and source metadata for archival capture and live Manager memory. Pure display fields come from session_display without importing the pane.,
# ]
def antigravity_session(record):
    """One shared stored execution-to-session projection for History and live Manager memory."""
    from session_display import host_row_fields
    fields = host_row_fields(record)
    eid = record['execution_id']
    key, core = 'antigravity:' + eid, _core(record.get('program'))
    parent = record.get('parent')
    labels = record.get('labels') or {}
    return {'key': key, 'id': eid, 'backend': 'antigravity', 'native_uuid': record.get('host_uuid') or eid[4:],
            'unit_key': 'program:' + core if core else 'session:' + key,
            'program_core': core, 'parent_key': 'antigravity:' + parent if str(parent).startswith('agy-') else None,
            'kind': 'session', 'role': record.get('role'), 'title': fields.get('title') or labels.get('title') or eid,
            'chosen_name': fields.get('sessionLabel'), 'socket': fields.get('socket'),
            'manager_session': fields.get('managerSession'), 'cwd': record.get('cwd'),
            'created_at': stamp_ms(record.get('first_launched_at') or record.get('created')) or 0,
            'last_at': stamp_ms(record.get('recency') or record.get('last_input_at') or record.get('updated_at') or
                                record.get('first_launched_at') or record.get('created')) or 0,
            'close_reason': record.get('close_reason'), 'outcome': record.get('outcome'),
            'source_json': compact(record)}


def native_id(value):
    """A native message or call id the archive keeps: a non-empty string of at most 256 characters."""
    return isinstance(value, str) and 0 < len(value) <= 256


def tool_entry(name, status, value, child=None, ident=None):
    entry = {'name': name, 'status': status, 'preview': compact(value)[:120], 'child': child}
    if native_id(ident):
        entry['id'] = ident
    return entry


def note_unknown(reduced, kind):
    key = str(kind or '<missing>')
    counts = reduced.notes['unknown_record_types']
    counts[key] = counts.get(key, 0) + 1


def notice_label(text):
    """An OpenCode notice's wake label, never its output: the opening tag (`<shell … command="…">`, `<subagent …
    description="…">`, which may span lines) through the `>` that ends a line, else the first line; at most
    NOTICE_LABEL characters."""
    if not isinstance(text, str):
        return ''
    end = text.find('>\n') if text.startswith('<') else -1
    label = text[:end + 1] if end >= 0 else text.split('\n', 1)[0]
    return label if len(label) <= NOTICE_LABEL else label[:NOTICE_LABEL - 1] + '…'


# @beacon[
#   id=opc-history@reduce_claude,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one archive Claude reducer: file-order prompts and answers with split response ids and tool input previews/status/child links, never thinking or outputs. V3 delivered attachments call the shared queued_message recognition and retain unchanged native input ids, origin precedence and body bytes; accepts optional typed fork_at (epoch seconds) forwarded to TurnLedger so native forks exclude copied base history without prompt parsing.,
# ]
def reduce_claude(path, *, subagent=False, children=None, native_uuid=None, fork_at=None):
    """Reduce one JSONL transcript; TurnLedger is used only for its existing display facts."""
    reduced, children = Reduced(), children or {}
    stat = Path(path).stat()
    ledger = TurnLedger(native_uuid if not subagent else None, fork_at=fork_at)
    agent = Path(path).stem.removeprefix('agent-') if subagent else None
    pending, pending_id, last_uuid = [], None, None
    results, calls = {}, {}

    def flush():
        nonlocal pending, pending_id
        if not pending:
            return
        ordered = sorted(pending, key=lambda r: r['apiBlockIndex']) if all(
            type(r.get('apiBlockIndex')) is int for r in pending) else pending
        first, text, tools = pending[0], [], []
        for record in ordered:
            message = record.get('message') if isinstance(record.get('message'), dict) else {}
            content = message.get('content') or []
            if isinstance(content, str):
                content = [{'type': 'text', 'text': content}]
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'text' and isinstance(block.get('text'), str):
                    text.append(block['text'])
                elif block.get('type') == 'tool_use':
                    ident = block.get('id')
                    entry = tool_entry(str(block.get('name') or '?'), results.get(ident, 'unknown'),
                                       block.get('input'), children.get(ident), ident)
                    tools.append(entry)
                    if isinstance(ident, str):
                        calls.setdefault(ident, []).append(entry)
        if any(text) or tools:
            # V2 id: the provider message id these records were coalesced by (the ☆ key of an assistant message).
            value = turn('assistant', stamp_ms(first.get('timestamp')), '\n'.join(text), pending_id)
            if tools:
                value['tools'] = tools
            model = (first.get('message') or {}).get('model')
            effort = next((r['effort'] for r in pending if isinstance(r.get('effort'), str)), None)
            if isinstance(model, str):
                value['model'] = model
            if effort is not None:
                value['effort'] = effort
            add_turn(reduced, value)
        pending, pending_id = [], None

    known_drops = {'attachment', 'queue-operation', 'last-prompt', 'atis-latch', 'cost-state', 'mode', 'system'}
    for line, record in transcript_records(path):
        ledger.observe(line, agent)
        if record is None:
            flush()
            reduced.notes['unparsable_lines'] += 1
            continue
        if isinstance(record.get('uuid'), str):
            last_uuid = record['uuid']
        stamp = stamp_ms(record.get('timestamp'))
        if stamp is not None:
            if reduced.created_at is None:
                reduced.created_at = stamp
            reduced.last_at = stamp
        if reduced.cwd is None and isinstance(record.get('cwd'), str):
            reduced.cwd = record['cwd']
        kind = record.get('type')
        if record.get('isMeta') is True or (not subagent and record.get('isSidechain') is True):
            flush()
            continue
        message = record.get('message') if isinstance(record.get('message'), dict) else {}
        ident = message.get('id')
        if kind == 'assistant':
            if pending and (ident is None or pending_id != ident):
                flush()
            pending_id = ident
            pending.append(record)
            continue
        flush()
        if kind == 'user':
            content, text = message.get('content'), []
            if isinstance(content, str):
                content = [{'type': 'text', 'text': content}]
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_result':
                    tool_id = block.get('tool_use_id')
                    status = 'error' if block.get('is_error') is True else 'ok'
                    if results.get(tool_id) == 'error':
                        status = 'error'
                    results[tool_id] = status
                    for entry in calls.get(tool_id, []):
                        entry['status'] = status
                elif block.get('type') == 'text' and isinstance(block.get('text'), str):
                    from claude_headless.lexical import is_system_reminder
                    if not is_system_reminder(block['text']):
                        text.append(block['text'])
            if any(text):
                from claude_headless.lexical import claude_user_origin
                value = turn('user', stamp, '\n'.join(text), record.get('uuid'))  # V2 id: the record uuid
                origin_kind = claude_user_origin(record, value['text'])
                if origin_kind is not None:
                    value['origin'] = origin_kind
                add_turn(reduced, value)
        elif (queued := queued_message(record)) is not None:
            # V3: a message delivered into the running turn; its id is the input's own uuid (the host's live row's),
            # else the record's should a turn here already carry it.
            source = queued['source_uuid']
            ident = source if source and all(t.get('id') != source for t in reduced.turns) else record.get('uuid')
            value = turn('user', stamp, queued['text'], ident)
            value['origin'] = queued['origin']
            add_turn(reduced, value)
        elif kind == 'cost-state':
            cost = record.get('totalCostUSD')
            reduced.cost = cost if type(cost) in (int, float) else None
            reduced.tokens = record.get('modelUsage')
        elif kind not in known_drops and not (isinstance(kind, str) and kind.startswith('api-request')):
            note_unknown(reduced, kind)
    flush()
    ledger.status = 'complete'
    ledger.unreadable = max(ledger.unreadable, reduced.notes['unparsable_lines'])
    reduced.facts, reduced.fork = ledger.summary(), ledger.fork_at is not None
    reduced.raw_bytes = stat.st_size
    reduced.witness = claude_transcript_witness(path, snapshot=(stat, last_uuid))
    return reduced


# @beacon[
#   id=opc-history@reduce_opencode,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one archive OpenCode reducer over unfiltered API messages: prompts shell commands answers compact input previews child links model/effort costs and tokens, never reasoning or outputs. V2 keeps each turn's msg_ id and each stub's prt_ part id (only when unique in its message, the live reader's rule), the ☆ item keys' parts. V3 keeps each idle end-of-turn marker as `end` (its outcome) on the last kept turn, and each synthetic notice (a background command or subagent finished) as a user turn of origin synthetic holding only its notice_label; system, skill, compaction and switch messages stay dropped. Raw-size accounting uses JSON escapes for lone UTF-16 output code units; canonical reduced-body UTF-8 is unchanged.,
# ]
def reduce_opencode(info, messages):
    reduced = Reduced(created_at=int((info.get('time') or {}).get('created') or 0),
                      last_at=max(int((info.get('time') or {}).get(k) or 0) for k in ('updated', 'idle')))
    costs, tokens = [], {'input': 0, 'output': 0, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}
    dropped = {'system', 'skill', 'compaction'}
    for message in messages:
        # JSON's wire form escapes lone UTF-16 code units in cropped tool output.
        # Those outputs are discarded below; do not require them to be UTF-8 text
        # merely to count source bytes. The kept body still uses strict §3.4 UTF-8.
        reduced.raw_bytes += len(compact(message).encode('utf-8', errors='backslashreplace'))
        if not isinstance(message, dict):
            reduced.notes['unparsable_lines'] += 1
            continue
        kind = oc_client.msg_type(message)
        stamp = oc_client.msg_created(message) or None
        if kind in ('user', 'shell'):
            text = message.get('command') if kind == 'shell' else oc_client.msg_text(message)
            if isinstance(text, str) and text:
                value = turn('user', stamp, text, message.get('id'))  # V2 id: the msg_… id
                if kind == 'shell':
                    value['origin'] = 'shell'
                add_turn(reduced, value)
        elif kind == 'assistant':
            text = oc_client.msg_text(message)
            tools, found = [], oc_client.msg_tools(message)
            # V2 tool id: the prt_… part id, kept only when unique in its message (the live reader's own rule).
            unique = Counter(tool['id'] for tool in found if isinstance(tool['id'], str))
            for tool in found:
                child = tool['metadata'].get('sessionID') if tool['name'] == 'subagent' else None
                child = 'opencode:' + child if isinstance(child, str) and SESSION_ID.fullmatch(child) else None
                tools.append(tool_entry(tool['name'], {'completed': 'ok', 'error': 'error'}.get(
                    tool['status'], 'unknown'), tool['input'], child, tool['id'] if unique[tool['id']] == 1 else None))
            if text or tools:
                value = turn('assistant', stamp, text, message.get('id'))
                if tools:
                    value['tools'] = tools
                model = message.get('model') if isinstance(message.get('model'), dict) else {}
                if isinstance(model.get('id'), str):
                    value['model'] = model['id']
                if isinstance(model.get('variant'), str):
                    value['effort'] = model['variant']
                add_turn(reduced, value)
            if type(message.get('cost')) in (int, float):
                costs.append(message['cost'])
            counts = oc_client.msg_tokens(message)
            for key in ('input', 'output', 'reasoning'):
                tokens[key] += counts[key]
            for key in ('read', 'write'):
                tokens['cache'][key] += counts['cache'][key]
        elif kind == 'synthetic':
            # V3: what woke the agent (a background command or subagent finished), as its label, never its output.
            label = notice_label(message.get('text'))
            if label:
                value = turn('user', stamp, label, message.get('id'))
                value['origin'] = 'synthetic'
                add_turn(reduced, value)
        elif kind == 'idle':
            # V3: the end of a turn, on the turn that closes it (the live receipt's place), with its outcome.
            if reduced.turns:
                outcome = message.get('outcome')
                reduced.turns[-1]['end'] = outcome if isinstance(outcome, str) and outcome else 'unknown'
        elif kind not in dropped and not kind.endswith('-switched'):
            note_unknown(reduced, kind)
    reduced.cost, reduced.tokens = sum(costs) if costs else None, tokens
    # Reuse the live facts serializer, rather than defining its public shape twice.
    ledger = TurnLedger()
    ledger.status, ledger.records = 'complete', len(reduced.turns)
    ledger.models = dict.fromkeys(t['model'] for t in reduced.turns if 'model' in t)
    ledger.levels = dict.fromkeys(t['effort'] for t in reduced.turns if 'effort' in t)
    stamps = [t['ts'] / 1000 for t in reduced.turns if t['ts'] is not None]
    ledger.first, ledger.last = (min(stamps), max(stamps)) if stamps else (None, None)
    ledger.unreadable = reduced.notes['unparsable_lines']
    reduced.facts = ledger.summary()
    reduced.witness = opencode_witness(info, messages)
    return reduced


@dataclass
class Transcript:
    key: str
    path: Path
    native_uuid: str
    parent_key: str | None = None
    labels: dict | None = None


@dataclass
class Metrics:
    host_calls: list = field(default_factory=list)
    host_seconds: float = 0.0
    opencode_gets: int = 0
    opencode_seconds: float = 0.0
    telemetry_seconds: float = 0.0
    telemetry_errors: list = field(default_factory=list)


INVENTORY_IDS = 500
"""At most this many ids in one ``inventory by ids`` question (contract rev 1 §4)."""

TRIM_RECORD_KEYS = ('execution_id', 'program', 'role', 'socket', 'archived', 'native_transcript_path_expected', 'run_dir',
                    'last_activity_at', 'last_input_at', 'context_generation_started_at', 'first_launched_at',
                    'owner', 'state', 'pending_message_uuids', 'pending_recovery', 'native_session_state',
                    'background_unsettled', 'background_tasks', 'native_retry_active', 'native_queued_turns',
                    'native_wake_pending')
"""Every key of a host record the trim rules read: trim_plan itself and the rules it calls (rules.program_of,
rules.recency, rules.is_busy, settlement.owner_proved_gone, _claude_run_folder). A rule that reads another key adds it
here; test_claude_questions_c3_history's key guard fails until it does."""
TRIM_LABEL_KEYS = ('program_core', 'title', 'seat_base', 'pre_pass', 'registry_n', 'kind', 'warm_sid')
"""Every launch label the trim rules read."""

REMEMBERED_SHAPE = json.dumps([TRIM_RECORD_KEYS, TRIM_LABEL_KEYS])
"""The remembered rows' shape: a change to either key list starts History's remembered rows again from the beginning."""

REMEMBERED_DDL = """
CREATE TABLE IF NOT EXISTS remembered(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS host_rows(sid TEXT PRIMARY KEY, row BLOB NOT NULL);
"""
"""History's remembered host rows (RememberedHostRows): ``remembered`` holds ``store`` (the store's token, JSON),
``version`` (the card version the rows are current through) and ``shape`` (REMEMBERED_SHAPE); ``host_rows`` holds one
zlib JSON trim row (trim_record) per session."""


def trim_record(row):
    """One host record cut to the keys the trim rules read (TRIM_RECORD_KEYS, TRIM_LABEL_KEYS), and nothing else."""
    out = {key: row[key] for key in TRIM_RECORD_KEYS if key in row}
    labels = row.get('labels')
    if isinstance(labels, dict):
        out['labels'] = {key: labels[key] for key in TRIM_LABEL_KEYS if key in labels}
    elif 'labels' in row:
        out['labels'] = labels   # a malformed value stays as it was: the rules judge it
    return out


def inventory_rows(call, by, value):
    """Every page of one ``inventory`` question as summary rows, following its cursor (§4: pages are ordered by id)."""
    from claude_headless.client import ask_inventory
    rows, cursor, seen = [], None, set()
    while True:
        answer = ask_inventory(call, by, value, fields='summary', cursor=cursor)
        rows.extend(answer['rows'])
        if not answer.get('has_more'):
            return rows
        cursor = answer.get('cursor')
        if not answer['rows'] or not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError(f'host inventory by {by} made no progress')
        seen.add(cursor)


def remembered_rows_path(settings):
    """Where History remembers the host's rows: beside its archive, never inside it (derived and droppable)."""
    archive = str(settings.archive_path)
    return ':memory:' if archive == ':memory:' else Path(archive).with_name('host-rows.sqlite3')


def _row_id(row):
    return str(row.get('execution_id') or '') if isinstance(row, dict) else ''


# @beacon[
#   id=opc-history@RememberedHostRows,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=History's derived droppable SQLite cache (host-rows.sqlite3) of every Claude host session (tombstones included) cut to trim_record keys, tagged with store token and card version. read() asks the host changes feed from that version (never wait), folds updates via CAS and returns all rows; a store token/version/shape change or legacy host version-None fallback resets from scratch.,
# ]
class RememberedHostRows:
    """History's remembered host rows: every session's trim row (trim_record), current through one store's version.

    ``read(call)`` answers every host record, tombstones included, as of now: it asks ``changes`` since the remembered
    version (contract rev 1 §4; [ap:BQKQDF] items 17 and 42–44: never ``wait``), each changed session's row replacing
    its old one, and passes each answer's ``version`` (the version it is complete through) as the next ``since``. The
    rows belong to the store whose token they carry: an answer naming another store or none, a ``version`` below the
    remembered one (a store restored from a backup keeps its token), or a changed key list (REMEMBERED_SHAPE) starts
    again from version 0 with nothing kept. An answer the old way (``fallback``, or ``version`` None: every record, in
    no version order) is answered as it is and nothing is remembered from it. Each write is one short transaction that
    applies only while the remembered store and version are still the ones this read began from, so concurrent
    readers never interleave two walks.
    """

    ATTEMPTS = 3

    def __init__(self, path):
        self.path = path

    def _open(self, *, create):
        """The remembered rows' connection; None while the file does not exist and ``create`` is false."""
        memory = str(self.path) == ':memory:'
        if not memory and not create and not Path(self.path).exists():
            return None
        if not memory:
            Path(self.path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
        con.execute('PRAGMA busy_timeout=30000')
        if not memory:
            con.execute('PRAGMA journal_mode=WAL')
            os.chmod(self.path, 0o600)
        con.executescript(REMEMBERED_DDL)
        return con

    @staticmethod
    def _state(con):
        """The remembered (store token, version); (None, 0) when nothing, or another shape, is remembered."""
        values = dict(con.execute('SELECT key, value FROM remembered'))
        if values.get('shape') != REMEMBERED_SHAPE or 'store' not in values or 'version' not in values:
            return None, 0
        return json.loads(values['store']), int(values['version'])

    @staticmethod
    def _walk(call, since):
        """Every ``changes`` page from ``since``: ('old', rows) for an answer the old way; ('store', None) when the store
        changed under the walk or a version went backwards; else ('ok', (store token, version through, rows by id))."""
        from claude_headless.client import ask_changes
        changed, store, first = {}, None, True
        while True:
            answer = ask_changes(call, since, fields='summary')
            version = answer.get('version')
            if answer.get('fallback') or version is None:
                return 'old', answer['rows']
            if type(version) is not int or version < since:
                return 'store', None          # a version below since: another store (or one restored from a backup)
            token = answer.get('store')
            if first:
                store, first = token, False
            elif token != store:
                return 'store', None
            for row in answer['rows']:
                changed[_row_id(row)] = trim_record(row)   # version order: a later row of one session is newer
            if not answer.get('has_more'):
                return 'ok', (store, version, changed)
            if version == since and not answer['rows']:
                raise ValueError('host changes made no progress')
            since = version

    def read(self, call):
        """Every host record as a trim row, ordered by id: the remembered rows brought current through ``changes``."""
        con = self._open(create=False)
        try:
            for _attempt in range(self.ATTEMPTS):
                store, version = self._state(con) if con is not None else (None, 0)
                kind, found = self._walk(call, version if store is not None else 0)
                if kind == 'old':
                    if store is not None:   # the old way remembers nothing, and what was remembered is another store's
                        self._replace(con, (store, version), None, None, {}, fresh=True)
                    return sorted((trim_record(row) for row in found), key=_row_id)
                if kind == 'store':
                    if store is not None:
                        self._replace(con, (store, version), None, None, {}, fresh=True)
                    continue                  # start again from version 0 with nothing kept
                token, through, changed = found
                if store is not None and token != store:
                    self._replace(con, (store, version), None, None, {}, fresh=True)
                    continue                  # another store, or none named: its versions are not ours
                if token is None:
                    return sorted(changed.values(), key=_row_id)   # walked from 0, with nothing to remember it by
                if con is None:
                    con = self._open(create=True)
                rows = self._replace(con, (store, version), token, through, changed, fresh=store is None)
                if rows is not None:
                    return rows
            raise ValueError(f"host changes: History's remembered rows moved under {self.ATTEMPTS} reads")
        finally:
            if con is not None:
                con.close()

    def _replace(self, con, began, store, version, changed, *, fresh):
        """One compare-and-set write: apply ``changed`` (every row cleared first when ``fresh``) and remember (store,
        version, shape), or forget everything when ``store`` is None. Answers every row afterwards, or None (writing
        nothing) when the remembered state is no longer ``began``."""
        con.execute('BEGIN IMMEDIATE')
        try:
            if self._state(con) != began:
                con.execute('ROLLBACK')
                return None
            if fresh:
                con.execute('DELETE FROM host_rows')
            con.executemany('INSERT OR REPLACE INTO host_rows VALUES (?, ?)', [
                (sid, zlib.compress(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf-8')))
                for sid, row in changed.items() if sid])
            con.execute('DELETE FROM remembered')
            if store is not None:
                con.executemany('INSERT INTO remembered VALUES (?, ?)', (
                    ('store', json.dumps(store, sort_keys=True)), ('version', str(version)), ('shape', REMEMBERED_SHAPE)))
            rows = [json.loads(zlib.decompress(blob)) for (blob,) in con.execute('SELECT row FROM host_rows ORDER BY sid')]
            con.execute('COMMIT')
            return rows
        except BaseException:
            con.execute('ROLLBACK')
            raise


class Sources:
    """Read-only source access, injectable in tests; every host read is one of the host's questions (host_list)."""

    def __init__(self, projects=None, *, metrics=None, host_db=None, remembered=None, antigravity_root=None):
        self.projects = Path(projects) if projects else Path.home() / '.claude/projects'
        self.antigravity_root = Path(antigravity_root) if antigravity_root else Path.home() / '.gemini/antigravity-cli'
        self.metrics = metrics or Metrics()
        # Send receipts (their stamps) are read from the host database, read-only; a fixture tree reads none.
        self.host_db = Path(host_db) if host_db else HOST_DB if projects is None else None
        # History's remembered host rows: a RememberedHostRows or its file's path (None: beside the archive, at use).
        self.remembered = remembered
        self._transcripts = None
        self._host = None

    # @beacon[
    #   id=opc-history@Sources.transcripts,
    #   slice_labels=opc-history,opc-engine-stores,
    #   kind=ast,
    #   comment=Find Claude's transcripts by geometry: every project folder under ~/.claude/projects, its top-level .jsonl files and the subagents folder's agent transcripts; a subagent's parent and child keys come from the folder layout, its description and agentType from .meta.json. The transcript's place is discovered, never reported by the engine.,
    # ]
    def transcripts(self, *, refresh=False):
        if self._transcripts is None or refresh:
            import uuid
            found = {}
            for path in sorted(self.projects.glob('*/*.jsonl')):
                try:
                    native = str(uuid.UUID(path.stem))
                except ValueError:
                    continue
                key = 'claude:cc-' + native
                found[key] = Transcript(key, path, native)
            for path in sorted(self.projects.glob('*/*/subagents/agent-*.jsonl')):
                try:
                    native = str(uuid.UUID(path.parent.parent.name))
                except ValueError:
                    continue
                parent = 'claude:cc-' + native
                agent = path.stem.removeprefix('agent-')
                try:
                    labels = json.loads(path.with_suffix('.meta.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    labels = {}
                labels = labels if isinstance(labels, dict) else {}
                labels = {**labels, 'parentUuid': native, 'agentId': agent,
                          'agentType': labels.get('agentType'), 'description': labels.get('description')}
                key = parent + '/agent-' + agent
                found[key] = Transcript(key, path, native, parent, labels)
            self._transcripts = found
        return self._transcripts

    def child_links(self):
        """All meta-named tool children, even a launch with no child transcript yet."""
        links = {}
        for parent in self.transcripts().values():
            if parent.parent_key:
                continue
            for path in sorted((parent.path.with_suffix('') / 'subagents').glob('agent-*.meta.json')):
                try:
                    labels = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if isinstance(labels, dict) and isinstance(labels.get('toolUseId'), str):
                    links.setdefault(parent.key, {})[labels['toolUseId']] = (
                        parent.key + '/' + path.name.removesuffix('.meta.json'))
        return links

    # @beacon[
    #   id=opc@history_host_list,
    #   slice_labels=opc-history,opc-host-callers,opc-engine-stores,
    #   kind=ast,
    #   comment=History Claude summaries use session for one id, paged inventory for ids or programs, and remembered changes for all records; no whole-inventory list, health probe or wait for a host restart. Preserve per-selection metrics and raise unreadable sources rather than inventing an empty inventory.,
    # ]
    def host_list(self, **selector):
        """The selected host records: ``execution_ids=[…]`` or ``programs=[…]`` (CORE or [ap:CORE]) as summary rows,
        ``all=True`` as trim rows (trim_record: the keys the trim rules read).

        Each selection is the host question that answers it (contract rev 1 §4): one id ``session``, several
        ``inventory by ids`` (at most 500 a question), each program ``inventory by program``, and every record History's
        remembered rows brought current through ``changes`` (``remembered_rows``). Any other selection is refused.
        """
        start = time.perf_counter()
        self.metrics.host_calls.append(selector)
        try:
            from claude_headless.client import ask_session
            if self._host is None:
                from oc_backend import HostConnection, host_socket
                # connect() additionally calls health; this reader makes no health call.
                self._host = HostConnection(host_socket())
            host = self._host

            def call(method, **params):
                return host.call(method, wait=False, **params)

            keys = set(selector)
            if keys == {'all'} and selector['all'] is True:
                return self.remembered_rows().read(call)
            if keys == {'execution_ids'} and isinstance(selector['execution_ids'], (list, tuple)):
                ids = list(selector['execution_ids'])
                if len(ids) == 1:
                    row = ask_session(call, ids[0], fields='summary')['row']
                    return [row] if row is not None else []
                return [row for offset in range(0, len(ids), INVENTORY_IDS)
                        for row in inventory_rows(call, 'ids', ids[offset:offset + INVENTORY_IDS])]
            if keys == {'programs'} and isinstance(selector['programs'], (list, tuple)):
                found = {}
                for core in dict.fromkeys(_core(p) or p for p in selector['programs']):   # CORE or [ap:CORE], as v1
                    for row in inventory_rows(call, 'program', core):
                        found.setdefault(row.get('execution_id'), row)
                return sorted(found.values(), key=lambda row: str(row.get('execution_id') or ''))
            raise ValueError(f'History reads the host by execution_ids, programs or all, not {sorted(keys)}')
        finally:
            self.metrics.host_seconds += time.perf_counter() - start

    def remembered_rows(self):
        """History's remembered host rows (RememberedHostRows), beside the configured archive unless given."""
        if not isinstance(self.remembered, RememberedHostRows):
            path = self.remembered or remembered_rows_path(oc_history_settings.load())
            self.remembered = RememberedHostRows(path)
        return self.remembered

    def _antigravity_call(self, method, **params):
        """Stored native reads use the same fast host connection, never a state observation."""
        if self._host is None:
            from oc_backend import HostConnection, host_socket
            self._host = HostConnection(host_socket())
        return self._host.call(method, wait=False, **params)

    # @beacon[
    #   id=opc-host-callers@Sources.antigravity_list,
    #   slice_labels=opc-host-callers,opc-history,opc-engine-stores,
    #   kind=ast,
    #   comment=History reads at most 50 Neon changes pages from its stored store/version cursor, committing each page with its cards before asking for the next. A changed store resets the cursor and catches up over runs. Role selections remain indexed. The returned inventory is a repeatable SQLite view, not a whole feed held in memory; read-only plans use an in-memory overlay.,
    # ]
    def antigravity_list(self, role=None):
        """Read incremental committed cards, or the bounded indexed role selection."""
        if role is not None:
            import oc_agy
            rows = []
            for page in oc_agy.pages(lambda **cursor: self._antigravity_call(
                    'antigravity', operation='select', by='role', value=role, **cursor)):
                rows.extend(page['rows'])
            return rows
        con = getattr(self, '_history_con', None)
        writable = getattr(self, '_history_writable', False)
        if con is None:
            settings = oc_history_settings.load()
            con = open_archive(settings.archive_path, readonly=True)
        base, base_valid = None, False
        if not writable:
            base = con
            base_valid = bool(base is not None and base.execute(
                "SELECT 1 FROM sqlite_master WHERE name='neon_inventory'").fetchone())
            overlay = sqlite3.connect(':memory:', isolation_level=None)
            overlay.row_factory = sqlite3.Row
            overlay.executescript('CREATE TABLE meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);'
                                  'CREATE TABLE neon_inventory (execution_id TEXT PRIMARY KEY,version INTEGER,body TEXT);')
            if con is not None:
                value = meta_get(con, 'neon_inventory_cursor')
                if value:
                    meta_set(overlay, 'neon_inventory_cursor', value)
            con = self._neon_owned_con = overlay
        cursor = json.loads(meta_get(con, 'neon_inventory_cursor') or '{"store":null,"version":0}')
        pages = 0
        budget = getattr(self, '_neon_inventory_budget', 50)
        catching_up = getattr(self, '_neon_inventory_catching_up', False)
        while pages < budget:
            page = self._antigravity_call('antigravity', operation='changes', since=cursor['version'], limit=200)
            pages += 1
            store, version = page.get('store'), page.get('version')
            if store is None or type(version) is not int or not isinstance(page.get('rows'), list):
                raise ValueError('malformed Neon changes page')
            before_version = cursor['version']
            reset = cursor['store'] is not None and cursor['store'] != store
            con.execute('BEGIN IMMEDIATE')
            try:
                if reset:
                    con.execute('DELETE FROM neon_inventory')
                    base_valid = False
                    cursor = {'store': store, 'version': 0}
                else:
                    for row in page['rows']:
                        con.execute('INSERT INTO neon_inventory VALUES (?,?,?) ON CONFLICT(execution_id) '
                                    'DO UPDATE SET version=excluded.version,body=excluded.body',
                                    (row['execution_id'], row.get('version', version), compact(row)))
                    cursor = {'store': store, 'version': version}
                meta_set(con, 'neon_inventory_cursor', compact(cursor))
                con.commit()
            except BaseException:
                con.rollback()
                raise
            catching_up = reset or bool(page.get('has_more'))
            if not catching_up:
                break
            if not reset and version <= before_version:
                raise ValueError('Neon changes cursor did not advance')
        if hasattr(self, '_neon_inventory_budget'):
            self._neon_inventory_budget -= pages
        self._neon_inventory_catching_up = catching_up
        self.neon_inventory_status = 'inventory: catching up' if catching_up else 'inventory: current'

        class Inventory:
            def __iter__(self):
                if base_valid:
                    for row in base.execute('SELECT execution_id,body FROM neon_inventory ORDER BY execution_id'):
                        if not con.execute('SELECT 1 FROM neon_inventory WHERE execution_id=?', (row[0],)).fetchone():
                            yield json.loads(row[1])
                for row in con.execute('SELECT body FROM neon_inventory ORDER BY execution_id'):
                    yield json.loads(row[0])

        self._neon_inventory_view = Inventory()
        return self._neon_inventory_view

    def antigravity_select(self, by, value):
        """Stored Neon execution cards by index (program, execution_id, role, socket, parent), paged via oc_agy.pages."""
        import oc_agy
        rows = []
        for page in oc_agy.pages(lambda **cursor: self._antigravity_call(
                'antigravity', operation='select', by=by, value=value, **cursor)):
            rows.extend(page['rows'])
        return rows

    def antigravity_reduce(self, record):
        """The one reducer for both archival capture and memory's current live words."""
        return reduce_antigravity(self._antigravity_call, record['execution_id'], record=record)

    def _oc(self, operation, *args):
        # Count actual GET pages, while keeping oc_client's one paging implementation.
        original = oc_client.oc_raw

        def measured(method, *a, **kw):
            assert method == 'GET'
            start = time.perf_counter()
            self.metrics.opencode_gets += 1
            try:
                return original(method, *a, **kw)
            finally:
                self.metrics.opencode_seconds += time.perf_counter() - start

        oc_client.oc_raw = measured
        try:
            return operation(*args)
        finally:
            oc_client.oc_raw = original

    def opencode_sessions(self):
        return self._oc(oc_client.oc_sessions)

    def opencode_session(self, sid):
        return self._oc(oc_client.oc_session, sid)

    def opencode_messages(self, sid):
        return self._oc(oc_client.oc_messages, sid)

    def opencode_status(self):
        return self._oc(oc_client.oc_status)

    def live_witness(self, row):
        """Recompute the source's own witness, including the exact stored native prefix."""
        if row['backend'] == 'antigravity':
            return self.antigravity_reduce(json.loads(row['source_json'])).witness
        if row['backend'] == 'opencode':
            info = self.opencode_session(row['id'])  # clocks BEFORE message read
            return opencode_witness(info, self.opencode_messages(row['id']))
        kind = json.loads(row['witness']).get('kind')
        # A no-transcript launch may have produced its first file since this
        # operation's census. V2 must see it, not reuse an earlier absence.
        transcript = self.transcripts(refresh=kind == 'claude-record').get(row['key'])
        if transcript:
            return claude_transcript_witness(transcript.path)
        if kind == 'claude-transcript':
            raise FileNotFoundError(row['key'])
        records = self.host_list(execution_ids=[row['id']])
        record = next((r for r in records if r.get('execution_id') == row['id']), None)
        if record is None:
            raise FileNotFoundError(row['key'])
        return claude_record_witness(record)


# @beacon[
#   id=opc-history@Telemetry,
#   slice_labels=opc-history,opc-host-callers,
#   kind=ast,
#   comment=History's optional pane telemetry keeps the existing per-session calculations and one canonical program inventory per run: repeated session lineage and unit reads reuse that Inventory's Room membership answer. New captures read afresh; no cached trim or capture eligibility and no alternate state reader.,
# ]
class Telemetry:
    """The pane's own calculations, with one lazy, run-local program inventory and unit memo."""

    def __init__(self, metrics):
        self.metrics, self.lib, self.inv = metrics, None, None
        self.programs, self.memo = {}, {}

    def _read(self, fn, name):
        start = time.perf_counter()
        try:
            if self.lib is None:
                import oc_telemetry
                self.lib = oc_telemetry
                self.inv = self.lib.Inventory()
                # pane_session's lineage lookup and pane_program otherwise rebuild
                # every member through Room for each changed session of that program.
                self.inv.program = cache(self.inv.program)
            return fn()
        except (Exception, SystemExit) as error:  # telemetry is optional, never a session failure
            self.metrics.telemetry_errors.append({'key': name, 'error': str(error)})
            return None
        finally:
            self.metrics.telemetry_seconds += time.perf_counter() - start

    def session(self, sid):
        def read():
            entry = self.lib.pane_session(self.inv, sid)
            return self.lib.mark_live(entry, now_ms()) if entry is not None else None
        return self._read(read, sid)

    def program(self, core):
        if core not in self.programs:
            self.programs[core] = self._read(
                lambda: self.lib.pane_program(self.inv, f'[ap:{core}]', True, self.memo), core)
        return self.programs[core]

    def close(self):
        if self.inv is not None and self.inv.con is not None:
            self.inv.con.close()


# @beacon[
#   id=opc-history@compact_facts,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Build optional compact telemetry rows for one session via usage_db_turns (opening host.sqlite3 directly read-only via host_receipts for Claude): launch stamp, turns, tool inputs/clocks/classes/paths/exit in epoch ms. Catches all Exception and returns None when unreadable so the body archives regardless and trimming never waits on it.,
# ]
def compact_facts(backend, key, *, path=None, record=None, info=None, messages=None, sources=None):
    """History's compact copy of one session's telemetry (the ledger's turns and tool_calls), or None."""
    try:
        import usage_db_turns
        sid = key.split(':', 1)[1]
        if backend == 'claude':
            subagent = '/agent-' in sid
            native = sid.removeprefix('cc-').split('/')[0]
            host_db = getattr(sources, 'host_db', None)
            receipts = {} if subagent or host_db is None else usage_db_turns.host_receipts(host_db, [native])
            with Path(path).open('rb') as stream:
                facts = usage_db_turns.claude_facts(stream, sid, record or {}, receipts.get(native), subagent=subagent)
        else:
            facts = usage_db_turns.opencode_facts(sid, info, messages)
        facts.pop('warnings', None)
        return facts
    except Exception:  # noqa: BLE001 - telemetry is extra: never a failed archive
        return None


def _facts_row(key, facts):
    raw = compact(facts, sort_keys=True).encode('utf-8')
    return {'key': key, 'version': facts.get('v', 1), 'codec': 'zlib-json', 'body': zlib.compress(raw, 6),
            'sha256': hashlib.sha256(raw).hexdigest()}


# @beacon[
#   id=opc-history@backfill_facts,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one-off history facts --backfill: gives the compact copy to archived sessions that have none (archived before the facts table), from the live source while its witness still equals the stored one, else from its full original; never replaces a copy, never touches a row, body, the sweep or the trim gate. Short write transactions of a few sessions; each touched backup period is marked stale so the next export carries the copies.,
# ]
def backfill_facts(con, settings, *, sources=None, batch=20, limit=None):
    """Add `facts` to rows without one; returns counts by source and the failures."""
    sources = sources or Sources()
    rows = con.execute('SELECT * FROM sessions s WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.key=s.key) '
                       'ORDER BY s.key').fetchall()[:limit]
    report, pending, cached = Counter(), [], (None, {})
    originals = {p.name: p for p in Path(settings.originals_dir).glob('*/*.tar.gz')} if settings.originals_dir else {}

    def flush():
        if not pending:
            return
        con.execute('BEGIN IMMEDIATE')
        try:
            periods = set()
            for row, facts in pending:
                current = con.execute('SELECT witness, created_at FROM sessions WHERE key=?', (row['key'],)).fetchone()
                if current is None or current['witness'] != row['witness']:
                    report['changed_meanwhile'] += 1   # a recapture writes its own copy
                    continue
                inserted = con.execute(f"INSERT OR IGNORE INTO facts ({','.join(FACTS_COLUMNS)}) VALUES (?,?,?,?,?)",
                                       tuple(_facts_row(row['key'], facts)[c] for c in FACTS_COLUMNS)).rowcount
                report['written'] += inserted
                if inserted:
                    periods.add(period_for(current['created_at'], settings.export_grain))
            stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))
            if periods - stale:
                meta_set(con, 'export_stale_periods', compact(sorted(stale | periods)))
            con.commit()
        except BaseException:
            con.rollback()
            raise
        pending.clear()

    import usage_db_turns
    for row in rows:
        key, facts = row['key'], None
        backend, sid = key.split(':', 1)
        try:
            if backend == 'opencode':
                try:
                    info = sources.opencode_session(sid)
                    messages = sources.opencode_messages(sid)
                    if opencode_witness(info, messages) == row['witness']:
                        facts, how = compact_facts('opencode', key, info=info, messages=messages, sources=sources), 'live'
                except oc_client.OpenCodeError:
                    pass
            else:
                transcript = sources.transcripts().get(key)
                if transcript is not None and claude_transcript_witness(transcript.path) == row['witness']:
                    record = json.loads(row['source_json']) if '/agent-' not in sid else None
                    facts, how = compact_facts('claude', key, path=transcript.path, record=record, sources=sources), 'live'
            if facts is None:
                main = key.split('/agent-')[0].replace(':', '-') + '.tar.gz'
                if main in originals:
                    if cached[0] != main:
                        cached = (main, usage_db_turns.original_facts(originals[main]))
                    facts, how = cached[1].get(sid), 'original'
            if facts is None:
                report['no_source'] += 1
                continue
            facts.pop('warnings', None)
            pending.append((row, facts))
            report[how] += 1
        except Exception as error:  # noqa: BLE001 - one session's copy never stops the rest
            report['failed'] += 1
            report.setdefault('failures', []).append({'key': key, 'reason': f'{type(error).__name__}: {error}'[:200]})
        if len(pending) >= batch:
            flush()
    flush()
    return dict(report)


# @beacon[
#   id=opc-history@backfill_turns,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=The bounded one-off backfill of persisted V4 turn authorship: for every legacy or turn-table-less session, classify its stored body turns into session_turns rows and raise archive_version to 4 in short key-ordered transactions, leaving the compressed body byte-identical unless rewrite-bodies is asked. Each backfilled session's export period joins export_stale_periods in the same transaction, so a following export_archive re-images that period with the new turn rows. Never reads a live source, never rewrites history by accident, and resumes where it stopped.,
# ]
def backfill_turns(con, *, batch=50, max_seconds=None, rewrite_bodies=False, export_grain=None):
    """Populate ``session_turns`` for V1-V3 rows; ``batch`` is one transaction's size, not a total cap."""
    started = time.perf_counter()
    grain = export_grain or oc_history_settings.load().export_grain
    report = {'sessions': 0, 'turns': 0, 'rewritten': 0, 'skipped': 0, 'failed': [], 'stopped': None}
    last = ''
    while True:
        keys = [row[0] for row in con.execute(
            'SELECT s.key FROM sessions s WHERE s.key > ? AND (s.archive_version < ? OR NOT EXISTS '
            '(SELECT 1 FROM session_turns t WHERE t.key = s.key)) ORDER BY s.key LIMIT ?',
            (last, ARCHIVE_VERSION, batch))]
        if not keys:
            break
        progressed = 0
        con.execute('BEGIN IMMEDIATE')
        try:
            periods = set()
            for key in keys:
                stored = con.execute('SELECT archive_version, created_at FROM sessions WHERE key=?',
                                     (key,)).fetchone()
                body = con.execute('SELECT body FROM bodies WHERE key=?', (key,)).fetchone()
                if stored is None or body is None:
                    report['skipped'] += 1
                    continue
                try:
                    turns, turn_rows = _v4_turns(json.loads(zlib.decompress(body[0])), key=key)
                except (ValueError, zlib.error, TypeError, UnicodeError, AttributeError, RecursionError) as error:
                    report['failed'].append({'key': key, 'reason': f'{type(error).__name__}: {error}'[:200]})
                    continue
                con.execute('DELETE FROM session_turns WHERE key=?', (key,))
                _write_turn_rows(con, turn_rows)
                if rewrite_bodies:
                    raw = compact(turns).encode('utf-8')
                    compressed = zlib.compress(raw, 6)
                    con.execute('UPDATE bodies SET body=? WHERE key=?', (compressed, key))
                    con.execute('UPDATE sessions SET body_sha256=?,body_bytes=?,turns=? WHERE key=?',
                                (hashlib.sha256(raw).hexdigest(), len(compressed), len(turns), key))
                    report['rewritten'] += 1
                con.execute('UPDATE sessions SET archive_version=? WHERE key=?', (ARCHIVE_VERSION, key))
                periods.add(period_for(stored['created_at'], grain))
                report['sessions'] += 1
                report['turns'] += len(turn_rows)
                progressed += 1
            stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))
            if periods - stale:
                meta_set(con, 'export_stale_periods', compact(sorted(stale | periods)))
            con.commit()
        except BaseException:
            con.rollback()
            raise
        last = keys[-1]
        if not progressed:
            break   # every key in this page is unreadable: another pass would repeat it forever
        if max_seconds is not None and time.perf_counter() - started >= max_seconds:
            report['stopped'] = 'max-seconds'
            break
    report['duration_seconds'] = round(time.perf_counter() - started, 3)
    return report


# @beacon[
#   id=opc-history@programs_for_opencode,
#   slice_labels=opc-history,opc-engine,
#   kind=ast,
#   comment=Resolve program ownership for each session of one OpenCode read for History archive attribution, seal census (source_programs) and trim planning: delegates to engine.meta.rules.RunningOwners (launch stamp, parent links, title flagged) over the whole read, returning a six-character core or None plus any unclear problem (trim holds unclear owners instead of treating them as freestanding). opencode_row provides display fields only.,
# ]
def programs_for_opencode(by_id):
    """``{sid: (core, row, unclear)}`` for every session of one OpenCode read (``by_id``, the whole list: the ladder
    follows parent links inside it): ``core`` the program Meta's ownership ladder gives it (a six-character core; None:
    no program, a Manager's, or an owner it could not settle), ``row`` the App's display row (``opencode_row``; None
    for a parked warm fork, whose program still comes from the ladder) and ``unclear`` the ladder's problem when it
    could not settle the owner (else None)."""
    from engine.meta.rules import RunningOwners
    owners = RunningOwners(list(by_id.values()))
    out = {}
    for sid, info in by_id.items():
        owner = owners.owner(sid)
        out[sid] = (_core(owner.identity) if owner.kind == 'program' else None, opencode_row(info, by_id),
                    owner.problem if owner.kind == 'unknown' and owner.problem else None)
    return out


def unit_key(key, core, parents, cores):
    current, seen = key, set()
    while current not in seen:
        seen.add(current)
        core = core or cores.get(current)
        parent = parents.get(current)
        if not parent:
            break
        current = parent
    return 'program:' + core if core else 'session:' + current


def _upsert(con, table, columns, row):
    key, *rest = columns
    con.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
                f"ON CONFLICT({key}) DO UPDATE SET " + ','.join(f'{n}=excluded.{n}' for n in rest),
                tuple(row.get(n) for n in columns))


def refresh_unit(con, key, ledger, telemetry, at):
    members = con.execute('SELECT created_at,last_at,cost_usd,backend FROM sessions WHERE unit_key=?', (key,)).fetchall()
    if not members:
        con.execute('DELETE FROM units WHERE unit_key=?', (key,))
        return
    core = key.removeprefix('program:') if key.startswith('program:') else None
    seal = ledger.get(core, {})
    costs = [m['cost_usd'] for m in members if m['cost_usd'] is not None]
    value = {'unit_key': key, 'kind': 'program' if core else 'session', 'program_core': core,
             'first_at': min(m['created_at'] for m in members), 'last_at': max(m['last_at'] for m in members),
             'sessions': len(members), 'cost_usd': sum(costs) if costs else None,
             'backends_json': compact(sorted({m['backend'] for m in members})),
             'sealed_at': seal.get('sealed_at'), 'seal': seal.get('seal'),
             'telemetry_json': compact(telemetry) if telemetry is not None else None, 'archived_at': at}
    _upsert(con, 'units', UNIT_COLUMNS, value)


def _witness_kind(value):
    try:
        witness = json.loads(value)
        return witness.get('kind') if isinstance(witness, dict) else None
    except (ValueError, TypeError, RecursionError):
        return None


def _older_capture(new, old):
    """True when witness new is an earlier reading of the same source than witness old (L-35).

    A transcript is append-only: the same inode with fewer bytes, or an older mtime_ns,
    is an earlier reading. OpenCode's clocks only advance: an older time_updated is
    earlier; at the same time_updated, fewer messages or an older idle marker is. A newer
    time_updated with fewer messages is a revert, a later reading. Native stored
    disk prefixes compare complete byte frontiers for the same file identities.
    """
    try:
        new, old = json.loads(new), json.loads(old)
    except (ValueError, TypeError, RecursionError):
        return False
    if not isinstance(new, dict) or not isinstance(old, dict) or new.get('kind') != old.get('kind'):
        return False

    def clocks(witness, *names):
        return [witness.get(n) if type(witness.get(n)) in (int, float) else -1 for n in names]
    if new['kind'] == 'claude-transcript':
        return clocks(new, 'mtime_ns') < clocks(old, 'mtime_ns') or (
            new.get('ino') == old.get('ino') and clocks(new, 'size') < clocks(old, 'size'))
    if new['kind'] == 'opencode-session':
        names = ('time_updated', 'messages', 'time_idle')
        return clocks(new, *names) < clocks(old, *names)
    if new['kind'] == 'antigravity-native' and new.get('files') is not None and old.get('files') is not None:
        files = {item['path']: item for item in new['files']}
        for previous in old['files']:
            current = files.get(previous['path'])
            if current is None:
                return True
            if current['file_identity'][0] == previous['file_identity'][0] and (
                    current['offset'] < previous['offset']
                    or current['file_identity'][2] < previous['file_identity'][2]):
                return True
        if new['files'] == old['files']:
            for key, values in (old.get('automation') or {}).items():
                # Step pairs become lists in JSON; compare canonical values for every attribution kind.
                if not {compact(item) for item in values}.issubset(
                        {compact(item) for item in (new.get('automation') or {}).get(key, [])}):
                    return True
        return False
    if new['kind'] == 'antigravity-native' and new.get('epoch') == old.get('epoch'):
        if clocks(new, 'rows', 'generation') < clocks(old, 'rows', 'generation'):
            return True
        if clocks(new, 'rows', 'generation') == clocks(old, 'rows', 'generation'):
            # Receipt reconciliation only adds proved automation to an immutable native prefix.
            # An earlier overlapping read must not undo that authorship correction.
            return not {tuple(item) for item in old.get('automation', [])}.issubset(
                {tuple(item) for item in new.get('automation', [])})
    return False


# @beacon[
#   id=opc-history@v4_turns,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Builds one capture's V4 body turns and their session_turns rows together: the reducer's turn keeps its exact key order and gains author_kind and offset segments from the one classifier, so the body and the table can never disagree.,
# ]
def _v4_turns(turns, *, key=None):
    """The V4 body turns and their ``session_turns`` rows: the reducer's turn verbatim plus its authorship."""
    body, rows, previous = [], [], ''
    for turn in turns:
        item = dict(turn)
        author_kind, segments = classify_turn_metadata(item, previous)
        ordered = {}
        for name in ('seq', 'role', 'ts', 'text'):
            if name in item:
                ordered[name] = item[name]
        for name in ('id', 'tools', 'model', 'effort', 'origin', 'end'):
            if name in item:
                ordered[name] = item[name]
        for name, value in item.items():
            if name not in ordered:
                ordered[name] = value
        ordered['author_kind'] = author_kind
        ordered['segments'] = segments
        body.append(ordered)
        rows.append({'key': key, 'seq': item.get('seq'), 'turn_id': item.get('id'), 'role': item.get('role'),
                     'ts': item.get('ts'), 'origin': item.get('origin'), 'author_kind': author_kind,
                     'segments_json': compact(segments)})
        if item.get('role') == 'assistant':
            previous = str(item.get('text') or '')
    return body, rows


def _write_turn_rows(con, rows):
    con.executemany(f"INSERT INTO session_turns ({','.join(TURN_COLUMNS)}) "
                    f"VALUES ({','.join('?' for _ in TURN_COLUMNS)})",
                    [tuple(row.get(name) for name in TURN_COLUMNS) for row in rows])


# @beacon[
#   id=opc-history@write_session,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=The one session writer: normalize the row first (live identity and Manager session raise before any write), persist V4 body turns carrying author_kind and offset segments plus their session_turns rows, then take its publication lock without waiting so trimming defers only this key; preserve restored_at and commit row/body/turn table/compact-copy facts/unit together after rereading the stored row. Trimmed rows, transcript-to-record downgrades, older overlapping captures and equal witnesses write nothing.,
# ]
def write_session(con, row, reduced, *, ledger, unit_telemetry, settings=None):
    """Publish one capture atomically, or raise HistoryBusy for this key only."""
    row = dict(row)
    row.update(first_at=next((t['ts'] for t in reduced.turns if t['ts'] is not None), None),
               cost_usd=reduced.cost, tokens_json=compact(reduced.tokens) if reduced.tokens is not None else None,
               models_json=compact(list(dict.fromkeys(t['model'] for t in reduced.turns if 'model' in t))),
               levels_json=compact(list(dict.fromkeys(t['effort'] for t in reduced.turns if 'effort' in t))),
               turns=len(reduced.turns), turn_facts_json=compact(reduced.facts), notes_json=compact(reduced.notes),
               raw_bytes=reduced.raw_bytes, witness=reduced.witness, archive_version=ARCHIVE_VERSION)
    row = _prepare_session_row(row, migration=False)
    turns, turn_rows = _v4_turns(reduced.turns, key=row['key'])
    body = compact(turns).encode('utf-8')
    compressed = zlib.compress(body, 6)
    row.update(body_sha256=hashlib.sha256(body).hexdigest(), body_bytes=len(compressed))
    with history_session_locks(settings or oc_history_settings.load(), [row['key']], 'archive'):
        con.execute('BEGIN IMMEDIATE')
        try:
            old = con.execute('SELECT * FROM sessions WHERE key=?', (row['key'],)).fetchone()
            # A trimmed conversation's stored copy is the only one left: nothing
            # replaces it, not even a transcript re-created at its old path.
            if old and old['pruned_at'] is not None:
                con.rollback()
                return False
            # A concurrent transcript capture may have landed after this run's
            # census. A record-only launch must never replace that conversation.
            if old and _witness_kind(row['witness']) == 'claude-record' and _witness_kind(old['witness']) != 'claude-record':
                con.rollback()
                return False
            # An overlapping run may have landed a newer capture (and a prune may
            # have verified it) while this run held an older one.
            if old and _older_capture(row['witness'], old['witness']):
                con.rollback()
                return False
            # Recheck under SQLite's transaction: overlapping runs may already have landed it.
            if old and old['witness'] == row['witness'] and old['archive_version'] == ARCHIVE_VERSION:
                con.rollback()
                return False
            unit = con.execute('SELECT max(archived_at) FROM units WHERE unit_key IN (?,?)',
                               (row['unit_key'], old['unit_key'] if old else row['unit_key'])).fetchone()
            row['archived_at'] = max(now_ms(), old['archived_at'] + 1 if old else 0, (unit[0] or 0) + 1)
            row['pruned_at'] = None
            row['restored_at'] = old['restored_at'] if old else None
            if old and period_for(old['created_at']) != period_for(row['created_at']):
                _remember_export_periods(con, [period_for(value, grain)
                                             for value in (old['created_at'], row['created_at'])
                                             for grain in ('month', 'year')])
            _upsert(con, 'sessions', SESSION_COLUMNS, row)
            _upsert(con, 'bodies', ('key', 'codec', 'body'), {'key': row['key'], 'codec': 'zlib-json', 'body': compressed})
            con.execute('DELETE FROM session_turns WHERE key=?', (row['key'],))
            _write_turn_rows(con, turn_rows)
            if reduced.compact is not None:
                raw = compact(reduced.compact, sort_keys=True).encode('utf-8')
                _upsert(con, 'facts', FACTS_COLUMNS, {'key': row['key'], 'version': reduced.compact.get('v', 1),
                        'codec': 'zlib-json', 'body': zlib.compress(raw, 6), 'sha256': hashlib.sha256(raw).hexdigest()})
            else:
                con.execute('DELETE FROM facts WHERE key=?', (row['key'],))  # never a copy of an older capture
            refresh_unit(con, row['unit_key'], ledger, unit_telemetry, row['archived_at'])
            if old and old['unit_key'] != row['unit_key']:
                previous = con.execute('SELECT telemetry_json FROM units WHERE unit_key=?', (old['unit_key'],)).fetchone()
                refresh_unit(con, old['unit_key'], ledger, json.loads(previous[0]) if previous and previous[0] else None,
                             row['archived_at'])
            con.commit()
            return True
        except BaseException:
            con.rollback()
            raise


def cheap_match(old, *, path=None, info=None):
    if not old or old['archive_version'] != ARCHIVE_VERSION:
        return False
    witness = json.loads(old['witness'])
    if path is not None:
        stat = Path(path).stat()
        return witness.get('kind') == 'claude-transcript' and all(
            witness.get(k) == v for k, v in (('ino', stat.st_ino), ('size', stat.st_size), ('mtime_ns', stat.st_mtime_ns)))
    times = info.get('time') or {}
    return witness.get('kind') == 'opencode-session' and witness.get('time_updated') == times.get('updated') and (
        witness.get('time_idle') == times.get('idle'))


@dataclass
class Selection:
    program: str | None = None
    idle: float | None = None
    sessions: set | None = None
    all: bool = False
    dry_run: bool = False


# @beacon[
#   id=opc-history@session_times,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The last-resort clock rule: when both record and host clocks are absent use the source file's mtime_ns floored to epoch milliseconds for created_at and last_at; observed source clocks retain their existing precedence and no unknown-date sentinel is invented.,
# ]
def session_times(created_at, last_at, source_file):
    """Keep source clocks; only a wholly clockless source takes its file mtime."""
    if created_at is None and last_at is None:
        modified_at = int(os.stat(source_file).st_mtime_ns // 1_000_000)
        return modified_at, modified_at
    return (created_at if created_at is not None else 0,
            last_at if last_at is not None else 0)


def _mark_page_rows(page):
    """The rows of one Room mark page: Room answers `items=[...]` at the top level, `data` is null or carries the same list."""
    holders = [page.get("data"), page] if isinstance(page, dict) else [page]
    for holder in holders:
        if isinstance(holder, list):
            return holder
        if isinstance(holder, dict):
            for name in ("rows", "marks", "notes", "items", "results"):
                if isinstance(holder.get(name), list):
                    return holder[name]
    return []


def _page_more(page):
    """Whether one Room mark page names another page after it."""
    data = page.get("data") if isinstance(page, dict) else None
    marker = page.get("has_more", page.get("more")) if isinstance(page, dict) else None
    if marker is None and isinstance(data, dict):
        marker = data.get("has_more", data.get("more"))
    return bool(marker)


def _page_cursor(page):
    """The cursor one Room mark page names for the next page."""
    data = page.get("data") if isinstance(page, dict) else None
    for holder in (page, data):
        if isinstance(holder, dict):
            for name in ("next_cursor", "cursor"):
                if holder.get(name) is not None:
                    return holder[name]
    return None


def _raise_mark_page(page):
    """Fail closed on one refused Room mark page; a pending migration keeps its own error."""
    from engine.mark import MarkMigrationPendingError
    error = page.get("error") if isinstance(page, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    message = error.get("message") if isinstance(error, dict) else page.get("message")
    if code == "mark_migration_pending" or message == "mark_migration_pending":
        raise MarkMigrationPendingError(message or "mark_migration_pending")
    raise RuntimeError(message or code or "the mark store could not be read")


# @beacon[
#   id=opc-history@_room_names,
#   slice_labels=opc-history,opc-host-callers,
#   kind=ast,
#   comment=The capture sweep's session display names read only through Room.marks(kind="name"), paged to the last page and keyed by native UUID (the cc-/agy- prefixes and the ses_ form resolved back to the id the callers hold) so names.get(native_uuid) keeps answering for Claude, Antigravity and OpenCode. A refused page raises MarkMigrationPendingError rather than an empty map.,
# ]
def _room_names():
    """Active session display names by native UUID via Room.marks(kind='name') only."""
    from engine.room import Room
    room = Room.open()
    try:
        names = {}
        cursor = None
        while True:
            page = room.marks(kind='name', limit=100, cursor=cursor)
            if page.get('ok') is False or page.get('error'):
                _raise_mark_page(page)
            for row in _mark_page_rows(page):
                subject, value = row.get('subject'), row.get('value')
                if not isinstance(subject, str) or not isinstance(value, str) or not value:
                    continue
                if subject.startswith('session:cc-'):
                    native = subject[len('session:cc-'):]
                elif subject.startswith('session:agy-'):
                    native = subject[len('session:agy-'):]
                elif subject.startswith('session:ses_'):
                    native = subject[len('session:'):]
                else:
                    continue
                names[native.split('/agent-', 1)[0]] = value
            if not _page_more(page):
                break
            cursor = _page_cursor(page)
        return names
    finally:
        room.store.close()


# @beacon[
#   id=opc-history@archive,
#   slice_labels=opc-history,opc-host-callers,
#   kind=ast,
#   comment=Capture sweep seal and explicit archive runs census all runtimes through the source readers, with one 50-page Neon feed budget shared with the run's trim phase. Session display names come only from Room.marks(kind="name"), keyed by native UUID and failing closed pre-migration. Each feed page commits with its cursor; selected conversations use the existing reducer and idle cutoff. Publish sessions and units without replacing newer captures and defer publication-locked keys without waiting. A missing Neon transcript is source_gone only for an execution closed with proof that is already archived, or whose attested close decider is the collector's setup_failed (closed before its native prompt writer ran, so it never had a transcript); live or unproven absence fails. Pure display fields come from session_display without importing the pane.,
# ]
def archive(con, selection, *, sources=None, telemetry=None, settings=None):
    """Archive selected sources; a missing Neon transcript counts as gone only with ended proof and a prior copy,
    or ended proof and the collector's attested setup_failed close (it never had a transcript)."""
    settings = settings or oc_history_settings.load()
    sources = sources or Sources()
    sources._history_con, sources._history_writable = con, not selection.dry_run
    sources._neon_inventory_budget = 50  # shared with the trim phase of this run, not reset by its replans
    metrics, start = sources.metrics, time.perf_counter()
    owned_telemetry = telemetry is None
    telemetry = telemetry or Telemetry(metrics)
    report = {'archived': 0, 'unchanged': 0, 'failed': 0, 'skipped': 0, 'written': [], 'failures': [],
              'source_counts': {'claude': 0, 'subagents': 0, 'opencode': 0}, 'source_failures': [], 'forks': []}
    old = {r['key']: dict(r) for r in con.execute('SELECT * FROM sessions')}
    transcripts, records, unavailable = sources.transcripts(), {}, set()
    wanted = selection.sessions
    main_ids = sorted({t.parent_key.removeprefix('claude:') if t.parent_key else t.key.removeprefix('claude:')
                       for t in transcripts.values() if not wanted or t.key in wanted})

    def failed(key, error):
        report['failed'] += 1
        report['failures'].append({'key': key, 'reason': str(error) or type(error).__name__})

    if selection.program:
        try:
            records = {r['execution_id']: r for r in sources.host_list(programs=[selection.program])
                       if list_program(r) == selection.program}
        except Exception as error:
            failed('claude:program:' + selection.program, error)
            report['source_failures'].append({'source': 'claude', 'program': selection.program, 'reason': str(error)})
            unavailable.update(main_ids)
    else:
        for offset in range(0, len(main_ids), 200):
            ids = main_ids[offset:offset + 200]
            try:
                records.update({r['execution_id']: r for r in sources.host_list(execution_ids=ids)
                                if r.get('execution_id') in ids})
            except Exception as error:
                unavailable.update(ids)
                report['source_failures'].append({'source': 'claude', 'execution_ids': ids, 'reason': str(error)})
                for t in transcripts.values():
                    if (t.parent_key or t.key).removeprefix('claude:') in ids and (not wanted or t.key in wanted):
                        failed(t.key, error)
    try:
        infos = sources.opencode_sessions()
    except Exception as error:
        infos = []
        failed('opencode:*', error)
        report['source_failures'].append({'source': 'opencode', 'reason': str(error)})
    try:
        native_records = sources.antigravity_list()
    except Exception as error:
        native_records = []
        failed('antigravity:*', error)
        report['source_failures'].append({'source': 'antigravity', 'reason': str(error)})
    by_id = {s['id']: s for s in infos}
    attributed = programs_for_opencode(by_id)
    parents = {t.key: t.parent_key for t in transcripts.values()}
    cores = {t.key: list_program(records.get('cc-' + t.native_uuid, {})) for t in transcripts.values()}
    for sid, info in by_id.items():
        key = 'opencode:' + sid
        parents[key] = 'opencode:' + info['parentID'] if info.get('parentID') else None
        cores[key] = attributed[sid][0]
    for record in native_records:
        native_row = antigravity_session(record)
        parents[native_row['key']] = native_row['parent_key']
        cores[native_row['key']] = native_row['program_core']
    ledger = oc_seal_ledger.read()
    cutoff = now_ms() - selection.idle * 3600000 if selection.idle is not None else None
    names = _room_names()  # read only; never set/forget
    from session_display import host_row_fields
    child_links = sources.child_links()

    def save(row, reduced):
        if cutoff is not None and row['last_at'] > cutoff:
            report['skipped'] += 1
            return
        previous = old.get(row['key'])
        if previous and previous['witness'] == reduced.witness and previous['archive_version'] == ARCHIVE_VERSION:
            report['unchanged'] += 1
            return
        if selection.dry_run:
            report['written'].append(row['key'])
            report['archived'] += 1
            return
        entry = telemetry.session(row['id'])
        row['telemetry_json'] = compact(entry) if entry is not None else None
        unit_telemetry = telemetry.program(row['program_core']) if row['program_core'] else None
        try:
            written = write_session(con, row, reduced, ledger=ledger, unit_telemetry=unit_telemetry, settings=settings)
        except HistoryBusy:
            report.setdefault('deferred', []).append(row['key'])
            report['skipped'] += 1
            return
        if written:
            report['archived'] += 1
            report['written'].append(row['key'])
        else:
            report['unchanged'] += 1

    try:
        for t in transcripts.values():
            if wanted and t.key not in wanted:
                continue
            eid, key = 'cc-' + t.native_uuid, t.key
            core = cores[key]
            if selection.program and core != selection.program:
                continue
            report['source_counts']['claude'] += 1
            report['source_counts']['subagents'] += int(t.parent_key is not None)
            if eid in unavailable:
                continue
            try:
                if key in old and (records.get(eid) or {}).get('archived'):
                    # Forgotten by a trim (completed or still pending): a file at the
                    # old path is a re-created fragment, never a newer capture (L-35).
                    report['unchanged'] += 1
                    report.setdefault('source_gone', []).append(key)
                    continue
                if cheap_match(old.get(key), path=t.path):
                    report['unchanged'] += 1
                    continue
                record = records.get(eid)
                fork_at = None
                if record and not t.parent_key:
                    from engine.meta.rules import fork_boundary_epoch
                    fork_at = fork_boundary_epoch(record)
                reduced = reduce_claude(t.path, subagent=bool(t.parent_key), children=child_links.get(key),
                                        native_uuid=t.native_uuid, fork_at=fork_at)
                reduced.compact = compact_facts('claude', key, path=t.path, record=record, sources=sources)
                fields = host_row_fields(record) if record else {}
                if t.parent_key:
                    source, role, title = t.labels, 'subagent', t.labels.get('description') or t.path.stem
                elif record:
                    source, role, title = record, record.get('role'), fields.get('title')
                else:
                    source, role, title = {'native': True, 'cwd': reduced.cwd}, None, t.native_uuid
                clock_record = (record or {}) if not t.parent_key else {}
                created_at, last_at = session_times(
                    reduced.created_at if reduced.created_at is not None else stamp_ms(clock_record.get('first_launched_at')),
                    reduced.last_at if reduced.last_at is not None else stamp_ms(list_recency(clock_record)),
                    t.path)
                row = {'key': key, 'unit_key': unit_key(key, core, parents, cores), 'backend': 'claude',
                       'id': key.removeprefix('claude:'), 'native_uuid': t.native_uuid, 'program_core': core,
                       'parent_key': t.parent_key, 'kind': 'subagent' if t.parent_key else 'session', 'role': role,
                       'title': title, 'chosen_name': names.get(t.native_uuid) if not t.parent_key else None,
                       'socket': fields.get('socket') if not t.parent_key else None,
                       'manager_session': fields.get('managerSession'), 'cwd': reduced.cwd or fields.get('cwd'),
                       'created_at': created_at, 'last_at': last_at,
                       'close_reason': (record or {}).get('close_reason'), 'outcome': (record or {}).get('outcome'),
                       'source_json': compact(source)}
                if reduced.fork:
                    report['forks'].append(key)
                save(row, reduced)
            except Exception as error:
                failed(key, error)
        if selection.program:
            for eid, record in records.items():
                key = 'claude:' + eid
                if key in transcripts:
                    continue
                report['source_counts']['claude'] += 1
                previous = old.get(key)
                if previous and _witness_kind(previous['witness']) != 'claude-record':
                    # A missing transcript is not evidence of a never-written launch.
                    report['unchanged'] += 1
                    report.setdefault('source_gone', []).append(key)
                    continue
                try:
                    reduced = Reduced(created_at=int((record.get('first_launched_at') or 0) * 1000),
                                      last_at=int((list_recency(record) or 0) * 1000),
                                      witness=claude_record_witness(record))
                    ledger_facts = TurnLedger()
                    ledger_facts.status = 'complete'
                    reduced.facts = ledger_facts.summary()
                    fields = host_row_fields(record)
                    save({'key': key, 'unit_key': 'program:' + selection.program, 'backend': 'claude', 'id': eid,
                          'native_uuid': record.get('native_uuid') or eid.removeprefix('cc-'),
                          'program_core': selection.program, 'kind': 'session', 'role': record.get('role'),
                          'title': fields.get('title'), 'chosen_name': names.get(record.get('native_uuid')),
                          'socket': fields.get('socket'), 'manager_session': fields.get('managerSession'),
                          'cwd': fields.get('cwd'), 'created_at': reduced.created_at, 'last_at': reduced.last_at,
                          'close_reason': record.get('close_reason'), 'outcome': record.get('outcome'),
                          'source_json': compact(record)}, reduced)
                except Exception as error:
                    failed(key, error)
        for sid, info in by_id.items():
            key, (core, fields, _unclear) = 'opencode:' + sid, attributed[sid]
            if wanted and key not in wanted or selection.program and core != selection.program:
                continue
            report['source_counts']['opencode'] += 1
            try:
                times = info.get('time') or {}
                last = max(int(times.get(k) or 0) for k in ('updated', 'idle'))
                if cutoff is not None and last > cutoff:
                    report['skipped'] += 1
                    continue
                if cheap_match(old.get(key), info=info):
                    report['unchanged'] += 1
                    continue
                # The list is the session-info snapshot BEFORE its messages, as §3.5 requires.
                messages = sources.opencode_messages(sid)
                reduced = reduce_opencode(info, messages)
                reduced.compact = compact_facts('opencode', key, info=info, messages=messages, sources=sources)
                fields = fields or {}
                save({'key': key, 'unit_key': unit_key(key, core, parents, cores), 'backend': 'opencode', 'id': sid,
                      'native_uuid': session_ids.parse_session_id(sid).native_id,
                      'program_core': core, 'parent_key': parents[key],
                      'kind': 'subagent' if info.get('parentID') else 'session', 'role': fields.get('kind'),
                      'title': info.get('title'), 'socket': fields.get('socket'),
                      'manager_session': fields.get('managerSession'), 'cwd': fields.get('directory'),
                      'created_at': reduced.created_at, 'last_at': reduced.last_at,
                      'close_reason': info.get('close_reason'), 'outcome': info.get('outcome'),
                      'source_json': compact(info)}, reduced)
            except Exception as error:
                failed(key, error)
        for record in native_records:
            row = antigravity_session(record)
            key, core = row['key'], row['program_core']
            if wanted and key not in wanted or selection.program and core != selection.program:
                continue
            report['source_counts']['antigravity'] = report['source_counts'].get('antigravity', 0) + 1
            if _neon_forgotten(record) is not None and (key in old or not wanted):
                # Forgotten by Host.forget_neon (completed or still pending): stored events/inputs
                # are gone and raise event_not_retained; History already holds the permanent copy.
                report['unchanged'] += 1
                report.setdefault('source_gone', []).append(key)
                continue
            try:
                try:
                    reduced = sources.antigravity_reduce(record)
                except FileNotFoundError:
                    if _neon_ended(record) and (key in old or _neon_closed_at_setup(record)):
                        report['unchanged'] += 1
                        report.setdefault('source_gone', []).append(key)
                        continue
                    raise
                row['created_at'] = reduced.created_at if reduced.created_at is not None else row['created_at']
                row['last_at'] = reduced.last_at if reduced.last_at is not None else row['last_at']
                row['unit_key'] = unit_key(key, core, parents, cores)
                row['chosen_name'] = names.get(row['native_uuid']) or row.get('chosen_name')
                save(row, reduced)
            except Exception as error:
                if key in old and (getattr(error, 'code', None) == 'event_not_retained'
                                   or 'was forgotten:' in str(error)):
                    report['unchanged'] += 1
                    report.setdefault('source_gone', []).append(key)
                    continue
                failed(key, error)
        if wanted:
            found = (set(transcripts) | {'opencode:' + sid for sid in by_id} |
                     {'antigravity:' + r['execution_id'] for r in native_records})
            for key in sorted(wanted - found):
                failed(key, 'source-gone')
    finally:
        if owned_telemetry:
            telemetry.close()
    report['duration_seconds'] = time.perf_counter() - start
    programs = {}
    for record in records.values():
        core = list_program(record)
        if core:
            programs[core] = max(programs.get(core, 0), int((list_recency(record) or 0) * 1000))
    for sid, info in by_id.items():
        core = attributed[sid][0]
        if core:
            programs[core] = max(programs.get(core, 0), *(int((info.get('time') or {}).get(k) or 0)
                                                        for k in ('updated', 'idle')))
    for record in native_records:
        row = antigravity_session(record)
        if row['program_core']:
            programs[row['program_core']] = max(programs.get(row['program_core'], 0), row['last_at'])
    report['programs'] = programs
    report['metrics'] = vars(metrics)
    return report


# @beacon[
#   id=opc-history@history_log,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Retain complete restore/prune/backfill operation records in history-operations.log; never rotate these receipts with the pane's bounded history.log diagnostics.,
# ]
def history_log(message, settings=None):
    """The permanent operation record, separate from disposable child stdout/stderr diagnostics."""
    settings = settings or oc_history_settings.load()
    path = Path(settings.archive_path).parent / 'history-operations.log'
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'a', encoding='utf-8') as out:
            out.write(datetime.now(timezone.utc).isoformat() + ' history: ' + message + '\n')
    except OSError:
        pass


def source_programs(sources):
    """Metadata-only census for an explicit seals --backfill (archive already has its census)."""
    programs, failures = {}, []
    ids = sorted({'cc-' + t.native_uuid for t in sources.transcripts().values()})
    for offset in range(0, len(ids), 200):
        batch = ids[offset:offset + 200]
        try:
            for record in sources.host_list(execution_ids=batch):
                core = list_program(record)
                if core:
                    programs[core] = max(programs.get(core, 0), int((list_recency(record) or 0) * 1000))
        except Exception as error:
            failures.append({'source': 'claude', 'reason': str(error)})
    try:
        by_id = {s['id']: s for s in sources.opencode_sessions()}
        attributed = programs_for_opencode(by_id)
        for sid, info in by_id.items():
            core = attributed[sid][0]
            if core:
                programs[core] = max(programs.get(core, 0), *(int((info.get('time') or {}).get(k) or 0)
                                                            for k in ('updated', 'idle')))
    except Exception as error:
        failures.append({'source': 'opencode', 'reason': str(error)})
    return programs, failures


# @beacon[
#   id=opc-history@backfill_seals,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one-time seals --backfill path: discovered/archive cores without a ledger line, the root's pure raw program_interface block then oc_sessions.seal_created_ms; reopened roots stay unsealed and zero creation time uses logged last activity. Source-census failures from the archive run or this census keep the completion marker pending; complete reads alone close it. The existing ledger module writes the index; Workflowy is read only.,
# ]
def backfill_seals(con, *, programs=None, sources=None, workflowy_factory=None, settings=None, source_failures=None):
    settings, sources = settings or oc_history_settings.load(), sources or Sources()
    start, discovered, failures = time.perf_counter(), {}, list(source_failures or [])
    if programs is None:
        discovered, census_failures = source_programs(sources)
        failures.extend(census_failures)
    else:
        discovered.update(programs)
    for row in con.execute('SELECT program_core,max(last_at) FROM sessions WHERE program_core IS NOT NULL GROUP BY program_core'):
        discovered[row[0]] = max(discovered.get(row[0], 0), row[1])
    ledger = oc_seal_ledger.latest()   # a reopened core has its line: never backfilled back to sealed
    cores = sorted(set(discovered) - set(ledger))
    report = {'cores': len(cores), 'sealed': 0, 'workflowy_reads': 0, 'workflowy_seconds': 0.0,
              'fallbacks': [], 'failures': failures}
    if cores:
        from oc_common import Workflowy, extract_yaml_block
        from oc_sessions import READ_CONCURRENCY, seal_created_ms

        async def work():
            sem = asyncio.Semaphore(READ_CONCURRENCY)
            async with (workflowy_factory or Workflowy)() as wf:
                async def one(core):
                    try:
                        async with sem:
                            report['workflowy_reads'] += 1
                            before = time.perf_counter()
                            try:
                                _name, note = await wf.read_note(f'[ap:{core}]')
                            finally:
                                report['workflowy_seconds'] += time.perf_counter() - before
                        iface = (extract_yaml_block(note, 'program_interface') or {}).get('program_interface')
                        if not iface or not iface.get('seal') or ('state' in iface and iface['state'] != 'sealed'):
                            return
                        seal = str(iface['seal'])
                        async with sem:
                            report['workflowy_reads'] += 1
                            before = time.perf_counter()
                            try:
                                sealed_at = await seal_created_ms(wf, core, seal)
                            finally:
                                report['workflowy_seconds'] += time.perf_counter() - before
                        if not sealed_at:
                            sealed_at = discovered[core]
                            report['fallbacks'].append(core)
                            history_log(f'seal backfill {core}: creation time unavailable; using last activity {sealed_at}', settings)
                        oc_seal_ledger.append(core, sealed_at, seal, 'backfill')
                        report['sealed'] += 1
                    except Exception as error:
                        report['failures'].append({'core': core, 'reason': str(error)})
                await asyncio.gather(*(one(core) for core in cores))
        try:
            asyncio.run(work())
        except Exception as error:
            report['failures'].append({'source': 'workflowy', 'reason': str(error)})
    if not report['failures']:
        meta_set(con, 'seals_backfilled_at', now_ms())
    report['duration_seconds'] = time.perf_counter() - start
    history_log('seal backfill ' + compact(report), settings)
    return report


# @beacon[
#   id=opc-history@refresh_seals,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Copy current oc_seal_ledger.read() (sealed_at, seal) into archive.sqlite3.units program rows inside BEGIN IMMEDIATE, advancing archived_at for export without rewriting session rows.,
# ]
def refresh_seals(con):
    """Ledger-only unit metadata changes are export changes, never session rewrites."""
    ledger, changed = oc_seal_ledger.read(), []
    con.execute('BEGIN IMMEDIATE')
    try:
        for row in con.execute('SELECT unit_key,program_core,sealed_at,seal,archived_at FROM units WHERE kind=\'program\''):
            entry = ledger.get(row['program_core'], {})
            if (row['sealed_at'], row['seal']) == (entry.get('sealed_at'), entry.get('seal')):
                continue
            con.execute('UPDATE units SET sealed_at=?,seal=?,archived_at=? WHERE unit_key=?',
                        (entry.get('sealed_at'), entry.get('seal'), max(now_ms(), row['archived_at'] + 1), row['unit_key']))
            changed.append(row['unit_key'])
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return changed


def finish_archive_run(con, settings, result, *, sources=None, backfill=False, workflowy_factory=None):
    if backfill and not meta_get(con, 'seals_backfilled_at'):
        result['seals'] = backfill_seals(con, programs=result['programs'], sources=sources,
                                        workflowy_factory=workflowy_factory, settings=settings,
                                        source_failures=result.get('source_failures', []))
    result['seal_units_updated'] = refresh_seals(con)
    result['exports'] = export_archive(con, settings)
    return result


HISTORY_LOCK_NAME = 'history-run.lock'   # legacy exclusive runs; new participants hold this shared for compatibility
HISTORY_MAINTENANCE_LOCK_NAME = 'history-maintenance.lock'
HISTORY_CAPTURE_LOCK_NAME = 'history-capture.lock'
HISTORY_LOCK_WAIT_SECONDS = 900          # maintenance admission and per-key publication waits; capture never waits
_history_lock_held = threading.local()   # re-entry in one thread: the sweep's own prune runs inside its lock


class HistoryBusy(RuntimeError):
    """Another History run holds the run lock; `holder` is what it wrote there (verb, pid, since)."""

    def __init__(self, holder):
        self.holder = holder
        what = holder.get('verb') or 'another History run'
        super().__init__(f"the {what} (pid {holder.get('pid', '?')}, since {holder.get('since', '?')}) holds the History lock")


@contextmanager
def _history_file_lock(settings, verb, lock_name, *, wait_seconds=0, shared=False, reentrant=False):
    """One WSL flock; shared holders never rewrite the legacy diagnostic record."""
    path = Path(settings.lock_dir) / lock_name
    held = getattr(_history_lock_held, 'paths', set())
    if reentrant and path in held:
        yield
        return
    if str(path.absolute()).startswith('/mnt/'):
        raise RuntimeError(f'History lock {path} is on a mounted Windows drive, where flock is unreliable: '
                           'lock_dir must be a WSL folder')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline, told = time.monotonic() + wait_seconds, False
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                try:
                    holder = json.loads(os.pread(fd, 4096, 0) or b'{}')
                except ValueError:
                    holder = {}
                holder = holder if isinstance(holder, dict) else {}
                if time.monotonic() >= deadline:
                    raise HistoryBusy(holder) from None
                if not told:
                    print(f'history {verb}: waiting for {HistoryBusy(holder)} to be released', file=sys.stderr, flush=True)
                    told = True
                time.sleep(min(1, max(0, deadline - time.monotonic())))
        if not shared:
            os.ftruncate(fd, 0)
            os.pwrite(fd, compact({'verb': verb, 'pid': os.getpid(),
                                   'since': datetime.now(timezone.utc).isoformat(timespec='seconds')}).encode(), 0)
        if reentrant:
            _history_lock_held.paths = held
            held.add(path)
        try:
            yield
        finally:
            if reentrant:
                held.discard(path)
            if not shared:
                os.ftruncate(fd, 0)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# @beacon[
#   id=opc-history@history_lock,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Maintenance admission: exclusive history-maintenance.lock serializes sweeps and real prunes, re-entrant only by exact path in one thread. A shared history-run.lock held for the whole run excludes legacy exclusive capture/sweep/prune binaries atomically, without excluding new captures. Busy maintenance waits at most wait_seconds, then raises HistoryBusy.,
# ]
@contextmanager
def history_lock(settings, verb, *, wait_seconds=0):
    """Serialize maintenance, sharing the legacy fence with all new captures."""
    with _history_file_lock(settings, verb, HISTORY_MAINTENANCE_LOCK_NAME,
                            wait_seconds=wait_seconds, reentrant=True):
        with _history_file_lock(settings, verb, HISTORY_LOCK_NAME, wait_seconds=wait_seconds, shared=True):
            yield


# @beacon[
#   id=opc-history@history_capture_lock,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Capture-only exclusive admission plus a shared history-run.lock held for the whole capture: new maintenance shares that fence, while legacy exclusive holders still exclude capture until natural exit. Kernel flock modes arbitrate compatibility without marker reads or a check/use gap. Neither acquisition waits or re-enters maintenance.,
# ]
@contextmanager
def history_capture_lock(settings):
    """Independent admission with an atomic shared fence against legacy runs."""
    with _history_file_lock(settings, 'capture', HISTORY_CAPTURE_LOCK_NAME):
        with _history_file_lock(settings, 'capture', HISTORY_LOCK_NAME, shared=True):
            yield


# @beacon[
#   id=opc-history@history_session_locks,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Per-session WSL publication locks: writers try one key without waiting; pruning locks its whole planned removal closure before fresh verification through original/deletion/stamping. A shared legacy fence also protects archive-only writers from old exclusive maintenance. Busy unrelated keys never block capture; deterministic key order and ExitStack release partial acquisitions and every exception. Stable lock files are never unlinked under a waiter.,
# ]
@contextmanager
def history_session_locks(settings, keys, verb, *, wait_seconds=0):
    """Exclude publication only for these permanent keys, never for a whole sweep."""
    with ExitStack() as stack:
        stack.enter_context(_history_file_lock(settings, verb, HISTORY_LOCK_NAME,
                                                wait_seconds=wait_seconds, shared=True))
        for key in sorted(set(keys)):
            name = 'history-sessions/' + hashlib.sha256(key.encode('utf-8')).hexdigest() + '.lock'
            stack.enter_context(_history_file_lock(settings, verb, name, wait_seconds=wait_seconds))
        yield


# @beacon[
#   id=opc-history@tripwire_halt,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Return oc_tripwire.halt_in_force() for daily sweep and history_host_prune; catches every Exception and returns None (fail-open).,
# ]
def tripwire_halt() -> str | None:
    """The sentinel tripwire's halt reason while one stands (oc_tripwire.halt_in_force), else None; never raises."""
    try:
        import oc_tripwire
        return oc_tripwire.halt_in_force()
    except Exception:  # noqa: BLE001 — no tripwire, or an unreadable one, never stops History
        return None


# @beacon[
#   id=opc-history@sweep,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Daily maintenance under history-maintenance.lock: initializes keep_rule_since, unlinks stale original .tmp files (>24 h), archives conversations via Selection(idle=sweep_idle_hours, default 24 h), runs finish_archive_run (backfill_seals, refresh_seals, export_archive), then when trim_enabled and tripwire_halt() (fail-open) is clear runs history_trim.run(automatic=True) and one-time _send_keep_plan via Mail. Commits sweep/trim/keep-plan meta keys and atomically writes trim-status.json.,
# ]
def sweep(con, settings=None, *, sources=None, telemetry=None, workflowy_factory=None, host=None, pins=None):
    """Archive/publish, then trim by Keep on the daily timer, independently of the App.

    The maintenance lock admits only one sweep or real prune; pass its ownership
    to the trim executor without reacquiring it. Capture has its own admission
    and each trim action releases its publication locks before
    the next conversation, so capture continues throughout a long first trim.
    """
    import history_trim
    settings, sources = settings or oc_history_settings.load(), sources or Sources()
    result = None
    try:
        with history_lock(settings, 'sweep', wait_seconds=HISTORY_LOCK_WAIT_SECONDS):
            start = time.perf_counter()
            if settings.trim_enabled and meta_get(con, 'keep_rule_since') is None:
                meta_set(con, 'keep_rule_since', now_ms())
            _clean_original_temps(settings)
            result = archive(con, Selection(idle=settings.sweep_idle_hours), sources=sources, telemetry=telemetry, settings=settings)
            finish_archive_run(con, settings, result, sources=sources, backfill=True, workflowy_factory=workflowy_factory)
            halted = tripwire_halt() if settings.trim_enabled else None
            keep_delivery = None
            if halted:
                result['trim_skipped'] = halted
            elif settings.trim_enabled:
                result['trim'] = history_trim.run(con, settings, sources=sources, host=host, pins=pins,
                                       workflowy_factory=workflowy_factory, print_report=False, automatic=True,
                                       lock_held=True)
                if meta_get(con, 'keep_rule_card_at') is None:
                    saved_id = meta_get(con, 'keep_rule_card_mail_id')
                    keep_delivery = {'mail_id': int(saved_id) if saved_id else None,
                                     'attempt_seq': int(meta_get(con, 'keep_rule_card_attempt_seq') or 1)}
                    try:
                        outcome = _send_keep_plan(result['trim']['plan'], delivery=keep_delivery)
                        result['keep_plan'] = outcome
                        if outcome == 'failed':
                            raise RuntimeError(keep_delivery.get('error') or 'the first Keep plan Mail commit failed')
                    except Exception as error:
                        result.setdefault('failures', []).append({'source': 'keep plan', 'reason': str(error)})
                        result['failed'] += 1
                        history_log('first Keep plan: ' + str(error), settings)
            result['duration_seconds'] = time.perf_counter() - start
            con.execute('BEGIN IMMEDIATE')
            try:
                at = now_ms()
                if keep_delivery is not None:
                    meta_set(con, 'keep_rule_card_attempt_seq', keep_delivery['attempt_seq'])
                    if result.get('keep_plan') == 'delivered':
                        meta_set(con, 'keep_rule_card_at', at)
                        con.execute("DELETE FROM meta WHERE key='keep_rule_card_mail_id'")
                    elif keep_delivery.get('mail_id') is not None:
                        meta_set(con, 'keep_rule_card_mail_id', keep_delivery['mail_id'])
                    else:
                        con.execute("DELETE FROM meta WHERE key='keep_rule_card_mail_id'")
                meta_set(con, 'last_sweep_at', at)
                meta_set(con, 'last_sweep', compact({k: result[k] for k in ('archived', 'unchanged', 'failed', 'duration_seconds')}))
                if 'trim' in result:
                    meta_set(con, 'last_trim_at', at)
                    meta_set(con, 'last_trim', compact(_trim_counts(result['trim'])))
                con.commit()
            except BaseException:
                con.rollback()
                raise
            _write_trim_status(con, settings, result)
    except BaseException as error:
        _write_trim_status(con, settings, result, error=error)
        raise
    return result


def _clean_original_temps(settings):
    """Only interrupted original publications, hidden and more than a day old."""
    cutoff = now_ms() / 1000 - 86400
    for path in Path(settings.originals_dir).glob('*/.*.tmp'):
        try:
            if path.is_file() and not path.is_symlink() and path.stat().st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            pass  # another completed publication already removed it


def _trim_counts(trim):
    return {'trimmed': len(trim.get('deleted', [])),
            'held': trim.get('plan', {}).get('summary', {}).get('excluded_by_rule', {}),
            'failed': len(trim.get('failures', []))}


# @beacon[
#   id=opc-history@_write_trim_status,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Atomically replace private trim-status.json beside archive.sqlite3 at sweep completion, error or tripwire skip as the census health receipt.,
# ]
def _write_trim_status(con, settings, result=None, *, error=None):
    """The census's one S1 record, in UTC, by same-folder temporary file and rename."""
    result = result or {}
    trim = result.get('trim', {})
    counts = _trim_counts(trim)
    failures = [*result.get('failures', []), *result.get('source_failures', []),
                *result.get('exports', {}).get('failures', []),
                *result.get('seals', {}).get('failures', []), *trim.get('failures', [])]
    failed = (result.get('failed', 0) + len(result.get('exports', {}).get('failures', []))
              + len(result.get('seals', {}).get('failures', [])) + counts['failed'] + int(error is not None))

    def utc(at):
        return datetime.fromtimestamp(int(at) / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z') if at else None

    reasons = [str(error)] if error is not None else []
    reasons += [str(f.get('reason') or f.get('error') or f) for f in failures]
    if result.get('trim_skipped'):
        reasons.append(result['trim_skipped'])
        failed += 1
    value = {'at': utc(now_ms()), 'ok': not bool(failed or failures),
             'last_sweep_at': utc(meta_get(con, 'last_sweep_at')),
             'last_trim_at': utc(meta_get(con, 'last_trim_at')),
             **counts, 'failed': failed,
             'error': '; '.join(dict.fromkeys(reasons)) or (f'History sweep reported {failed} failures' if failed else None)}
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix='.trim-status-', suffix='.tmp', dir=folder)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            output.write(compact(value) + '\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, folder / 'trim-status.json')
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


# @beacon[
#   id=opc-history@_send_keep_plan,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Reconcile the one-time Keep-plan transition Mail obligation (history:keep-plan:<seq>) through Room.mail_get and oc_steer.run_manager, advancing attempt_seq on withdrawn/returned mail so sweep commits keep_rule_card_* meta keys.,
# ]
def _send_keep_plan(plan, *, delivery: dict) -> str:
    """Reconcile one deterministic Keep-plan Mail obligation as delivered, pending or failed, without native probes.

    ``delivery`` carries the id and attempt back to sweep's existing final transaction. A crash before that
    transaction retries the same deterministic key (including the next key after a terminal prior attempt).
    """
    import oc_archive_schedule
    import oc_managers
    import oc_steer

    text = io.StringIO()
    with redirect_stdout(text):
        print('History keeps a sealed program live while it has Keep or a program ★; new programs are no longer starred automatically.')
        print('Please put this first dated plan to Dan. No conversation leaves before its eligibility date.')
        print_trim_plan(plan)
    from engine.room import Room

    def lookup(*, mid=None, key=None):
        room = Room.open()
        try:
            answer = room.mail_get(mid, key=key)
        finally:
            room.store.close()
        error = answer.get('error') or {}
        if key is not None and error.get('code') == 'not_found':
            return None
        if error or not answer.get('ok'):
            raise RuntimeError(f"Keep plan Mail read failed: {error.get('code') or 'unreadable'}")
        return answer['data']

    seq = int(delivery.get('attempt_seq') or 1)
    mail_key = f"history:keep-plan:{seq}"
    prior = (lookup(mid=delivery['mail_id']) if delivery.get('mail_id') is not None else lookup(key=mail_key))
    while prior is not None and prior['state'] in ('withdrawn', 'returned'):
        seq += 1
        mail_key = f"history:keep-plan:{seq}"
        delivery.update(attempt_seq=seq, mail_id=None)
        prior = lookup(key=mail_key)
    if prior is not None:
        delivery.update(attempt_seq=seq, mail_id=int(prior['id']))
        if prior['state'] == 'delivered':
            return 'delivered'
        if prior['state'] in ('pending', 'delivering', 'held', 'uncertain'):
            return 'pending'
        raise RuntimeError(f"Keep plan Mail has unexpected state {prior['state']!r}")

    async def send():
        who = {'kind': 'session', 'label': 'History Keep plan'}
        state = oc_archive_schedule.local_duty(await oc_managers.manager_state(who=who, env={}))
        args = oc_steer.build_parser().parse_args(['--manager', '--asks', '--file', '-'])
        args.live_recipient_only = True
        args.archive_notice = True
        args.mail_key = mail_key

        def committed(receipt):
            if receipt.get('backend') != 'mail' or type(receipt.get('mail_id')) is not int:
                raise ValueError('Keep plan requires a Mail dispatch with an integer mail_id')
            delivery['mail_id'] = receipt['mail_id']

        args.on_dispatch = committed
        with redirect_stdout(sys.stderr):
            return await oc_steer.run_manager(args, text.getvalue(), args.manager, who=who, state=state)

    code = asyncio.run(send())
    delivery['attempt_seq'] = seq
    if code:
        delivery['error'] = f"Keep plan Mail commit failed with exit {code}"
        return 'failed'
    prior = lookup(key=mail_key)
    if prior is None:
        raise RuntimeError('Keep plan committed Mail was not found')
    delivery['mail_id'] = int(prior['id'])
    if prior['state'] == 'delivered':
        return 'delivered'
    if prior['state'] in ('pending', 'delivering', 'held', 'uncertain'):
        return 'pending'
    if prior['state'] in ('withdrawn', 'returned'):
        delivery.update(attempt_seq=seq + 1, mail_id=None)
        return 'pending'
    raise RuntimeError(f"Keep plan Mail has unexpected state {prior['state']!r}")


# Projection limits govern diagnostic stdout, never the full result. JSON byte
# budgets include quotes/escapes; five lists * 20 items fit below 40 KiB, even
# with three maximal displayed ids and 64-bit counts.
SWEEP_FAILURE_LIMIT = 20
SWEEP_DISPLAY_IDS = 3
SWEEP_REASON_CHARS = 200
SWEEP_REASON_JSON_BYTES = 192
SWEEP_ID_JSON_BYTES = 48
SWEEP_PATH_JSON_BYTES = 512
SWEEP_SUMMARY_MAX_BYTES = 40 * 1024
TRIM_PLAN_RE = re.compile(r'^prune-plan-\d{8}T\d{6}\.\d{6}Z\.json$')


def _sweep_text(value, byte_limit, char_limit=200):
    """A bounded scalar prefix, never repr/JSON of an arbitrary nested payload."""
    if not isinstance(value, str):
        value = '' if value is None else '<' + type(value).__name__ + '>'
    text = ''.join('\ufffd' if 0xD800 <= ord(c) <= 0xDFFF else c for c in value[:char_limit])
    while len(compact(text).encode('utf-8')) > byte_limit:
        text = text[:-1]
    return text


def _sweep_count(value):
    return value if type(value) in (int, float) else len(value) if isinstance(value, (list, tuple, dict)) else 0


def _sweep_failures(items):
    """Full sequence count and twenty reason/id projections, with no nested copy."""
    projected = []
    for item in items[:SWEEP_FAILURE_LIMIT]:
        if isinstance(item, dict):
            reason = item.get('reason', item.get('error', item.get('detail', 'failure')))
            ids = item.get('execution_ids', item.get('ids'))
            if not isinstance(ids, (list, tuple)):
                ids = next(([item[key]] for key in ('key', 'id', 'core', 'program', 'period', 'source')
                            if key in item), [])
        else:
            reason, ids = item, []
        projected.append({'reason': _sweep_text(reason, SWEEP_REASON_JSON_BYTES, SWEEP_REASON_CHARS),
                          'ids_count': len(ids),
                          'ids': [_sweep_text(value, SWEEP_ID_JSON_BYTES) for value in ids[:SWEEP_DISPLAY_IDS]]})
    return projected, len(items)


# @beacon[
#   id=opc-history@sweep_summary,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Pure bounded sweep stdout projection: full counts and twenty reason/id samples per failure list with serialized UTF-8 bounds; keeps plan_path but no plan or growing detail and never changes full return metadata or exit truth.,
# ]
def sweep_summary(result):
    """Project diagnostics only; retain full return/meta/exit and receipt detail.

    Normal output is <=8 KiB; all five maximal failure samples fit the 40-KiB
    SWEEP_SUMMARY_MAX_BYTES. Reasons: <=200 chars /192 serialized JSON bytes;
    ids: <=48 JSON bytes each, three displayed; plan_path: <=512 JSON bytes.
    Nested/non-text values use type markers, not wholesale repr. Invalid UTF-16
    code units become replacement characters in diagnostics, never stored data.
    """
    summary = {key: _sweep_count(result.get(key, 0)) for key in ('archived', 'unchanged', 'failed', 'skipped')}
    summary['duration_seconds'] = result.get('duration_seconds') if type(result.get('duration_seconds')) in (int, float) else None
    if 'seal_units_updated' in result:
        summary['seal_units_updated'] = _sweep_count(result['seal_units_updated'])
    for key in ('failures', 'source_failures'):
        summary[key], summary[key + '_count'] = _sweep_failures(result.get(key, []))
    exports = result.get('exports', {})
    failures, count = _sweep_failures(exports.get('failures', []))
    summary['exports'] = {'exported': _sweep_count(exports.get('exported', [])),
                          'failures': failures, 'failures_count': count}
    if 'seals' in result:
        seals = result['seals']
        projected = {key: _sweep_count(seals[key]) for key in
                     ('cores', 'sealed', 'workflowy_reads', 'workflowy_seconds', 'duration_seconds', 'fallbacks') if key in seals}
        projected['failures'], projected['failures_count'] = _sweep_failures(seals.get('failures', []))
        summary['seals'] = projected
    if 'trim' in result:
        trim = result['trim']
        projected = {key: _sweep_count(trim.get(key, [])) for key in ('deleted', 'skipped', 'pending', 'waiting', 'originals')}
        projected['plan_path'] = _sweep_text(trim.get('plan_path'), SWEEP_PATH_JSON_BYTES, SWEEP_PATH_JSON_BYTES)
        projected['originals_bytes'] = sum(_sweep_count(item.get('bytes', 0)) for item in trim.get('originals', []))
        projected['failures'], projected['failures_count'] = _sweep_failures(trim.get('failures', []))
        summary['trim'] = projected
    return summary


CAPTURE_TORN_LIMIT_MS = 3600000   # a last line still half-written after an hour is broken, not mid-write
CAPTURE_STALE_MINUTES = 45        # status: three missed 15-minute captures (the backup's own 15m limit, plan §5.3)


# @beacon[
#   id=opc-history@capture,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=15-minute capture under history_capture_lock: archives all changed conversations (Selection() with no idle cutoff, open ones included) without seals/exports/trim or last_sweep_at; busy per-session keys defer without waiting. Converts OpenCode HTTP 404 and missing Claude transcript paths to gone, skips IncompleteTranscript torn final lines once and fails only if (ino, size, mtime_ns) is unchanged or elapsed >= 1 h (CAPTURE_TORN_LIMIT_MS), and persists capture_incomplete, last_capture_at and last_capture in meta.,
# ]
def capture(con, settings=None, *, sources=None, telemetry=None):
    """Copy changed conversations beside maintenance; the caller holds capture admission."""
    settings, sources = settings or oc_history_settings.load(), sources or Sources()
    start = time.perf_counter()
    result = archive(con, Selection(), sources=sources, telemetry=telemetry, settings=settings)
    if not sources.projects.is_dir():   # an unreachable source is a failure, never "nothing changed"
        result['failed'] += 1
        result['failures'].append({'key': 'claude:*', 'reason': f'no Claude transcripts folder at {sources.projects}'})
    previous = json.loads(meta_get(con, 'capture_incomplete') or '{}')
    transcripts, at = sources.transcripts(), now_ms()
    incomplete, failures, skipped, gone = {}, [], [], []
    for failure in result['failures']:
        key = failure.get('key') or ''
        transcript = transcripts.get(key)
        # Deleted by its owner after this run listed it (a throwaway session): nothing is left to capture.
        if key.startswith('opencode:ses_'):
            try:
                sources.opencode_session(key.removeprefix('opencode:'))
            except oc_client.OpenCodeError as error:
                if error.status == 404:
                    gone.append(key)
                    continue
            except Exception:  # noqa: BLE001 — unconfirmed: it stays the failure it was
                pass
        elif transcript is not None and not transcript.path.exists():
            gone.append(key)
            continue
        if failure.get('reason') != 'incomplete-last-line' or transcript is None:   # IncompleteTranscript's reason
            failures.append(failure)
            continue
        try:
            stat = transcript.path.stat()
        except OSError as error:
            failures.append({'key': failure['key'], 'reason': str(error)})
            continue
        seen, before = [stat.st_ino, stat.st_size, stat.st_mtime_ns], previous.get(failure['key']) or {}
        since = before.get('since', at)
        incomplete[failure['key']] = {'stat': seen, 'since': since}
        if before.get('stat') == seen or at - since >= CAPTURE_TORN_LIMIT_MS:
            failures.append({'key': failure['key'], 'reason': 'incomplete-last-line since '
                             + datetime.fromtimestamp(since / 1000, timezone.utc).isoformat(timespec='seconds')
                             + (', unchanged since the last capture' if before.get('stat') == seen else '')})
        else:
            skipped.append(failure['key'])
    result.update(failures=failures, failed=len(failures), incomplete=skipped, gone=gone,
                  duration_seconds=time.perf_counter() - start)
    result['state'] = 'failed' if failures else 'ok'
    con.execute('BEGIN IMMEDIATE')
    try:
        meta_set(con, 'capture_incomplete', compact(incomplete, sort_keys=True))
        meta_set(con, 'last_capture_at', now_ms())
        meta_set(con, 'last_capture', compact(capture_summary(result)))
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return result


def capture_summary(result):
    """One bounded journal/meta record, including per-key publication deferrals."""
    summary = {'state': result.get('state')}
    summary.update({key: _sweep_count(result.get(key, 0)) for key in ('archived', 'unchanged', 'skipped', 'incomplete', 'gone', 'failed')})
    summary['duration_seconds'] = round(result['duration_seconds'], 2) if type(result.get('duration_seconds')) in (int, float) else None
    for key in ('incomplete', 'gone'):
        summary[key + '_ids'] = [_sweep_text(value, SWEEP_ID_JSON_BYTES) for value in result.get(key, [])[:SWEEP_DISPLAY_IDS]]
    summary['deferred'] = len(result.get('deferred', []))
    summary['deferred_ids'] = [_sweep_text(value, SWEEP_ID_JSON_BYTES)
                               for value in result.get('deferred', [])[:SWEEP_DISPLAY_IDS]]
    summary['source_counts'] = {key: _sweep_count(value) for key, value in (result.get('source_counts') or {}).items()}
    if 'host_prune' in result:
        summary['host_prune'] = result['host_prune']
    for key in ('failures', 'source_failures'):
        summary[key], summary[key + '_count'] = _sweep_failures(result.get(key, []))
    return summary


def period_for(created_at, grain='month'):
    return datetime.fromtimestamp(created_at / 1000, timezone.utc).strftime('%Y' if grain == 'year' else '%Y-%m')


def export_path(settings, created_at):
    return Path(settings.export_dir) / f'session-history-{period_for(created_at, settings.export_grain)}.jsonl.gz'


def export_header(path):
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as source:
            header = json.loads(source.readline())
        if header.get('type') == 'header' and type(header.get('through')) is int:
            return header
    except (OSError, ValueError, EOFError, UnicodeError, AttributeError):
        pass
    return None


def _remember_export_periods(con, labels):
    """Remember departed periods transactionally, including ones now containing no rows."""
    known = set(json.loads(meta_get(con, 'export_periods') or '[]'))
    updated = known | set(labels)
    if updated != known:
        meta_set(con, 'export_periods', compact(sorted(updated)))


# @beacon[
#   id=opc-history@export_archive,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=One atomic month/year export writer from one read transaction: missing, stale or pre-v3 whole-period images (a period backfill_facts marked stale included) include source-clock relocations and remembered periods now empty; each session's compact-copy facts and its persisted session_turns rows follow it as their own lines. Header counts detect departures as well as through advances; gzip to same-folder temp then fsync/replace heals interrupted and overlapping publications. A conversation in the image being replaced that the archive has never seen (no row at all) is carried over verbatim with its unit and turn metadata, never dropped; the header counts it as carried.,
# ]
def export_archive(con, settings=None, *, month=None):
    """Publish complete periods, including seals and clock moves out of an old period."""
    settings = settings or oc_history_settings.load()
    folder, exported, failures = Path(settings.export_dir), [], []
    folder.mkdir(parents=True, exist_ok=True)
    known = None

    def never_seen(path, emitted_units):
        """Session lines (and their unit lines) in the old image whose key the archive has no row for."""
        nonlocal known
        if not path.exists():
            return [], []
        if known is None:
            known = {row[0] for row in con.execute('SELECT key FROM sessions')}
        sessions, units = [], {}
        try:
            with gzip.open(path, 'rt', encoding='utf-8') as source:
                for line in source:
                    value = json.loads(line)
                    if value.get('type') in ('session', 'facts', 'session_turns') and value.get('key') not in known:
                        # a never-seen session's compact copy and turn metadata travel with it, as written
                        sessions.append((value.get('unit_key') if value['type'] == 'session' else sessions[-1][0]
                                         if sessions else None, line.rstrip('\n')))
                    elif value.get('type') == 'unit':
                        units[value.get('unit_key')] = line.rstrip('\n')
        except (OSError, ValueError, EOFError, UnicodeError, AttributeError):
            return [], []  # an unreadable old image holds nothing that can be carried
        wanted = {unit for unit, _ in sessions if unit not in emitted_units and unit in units}
        return [line for _, line in sessions], [units[unit] for unit in sorted(wanted)]
    grain_sql = '%Y' if settings.export_grain == 'year' else '%Y-%m'
    period_sql = f"strftime('{grain_sql}',s.created_at / 1000.0,'unixepoch')"
    stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))   # copies added since (backfill_facts)
    con.execute('BEGIN')
    try:
        periods = {row['period']: dict(row) for row in con.execute(f"""SELECT {period_sql} AS period, count(*) AS sessions,
            count(DISTINCT s.unit_key) AS units,
            max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0))) AS through
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key GROUP BY period ORDER BY period""")}
        for label in json.loads(meta_get(con, 'export_periods') or '[]'):
            if len(label) == (4 if settings.export_grain == 'year' else 7):
                periods.setdefault(label, {'period': label, 'sessions': 0, 'units': 0, 'through': 0})
        for period in sorted(periods.values(), key=lambda row: row['period']):
            label = period['period']
            if month and label != (month[:4] if settings.export_grain == 'year' else month):
                continue
            path = folder / f'session-history-{label}.jsonl.gz'
            old = export_header(path)
            if (old and old.get('schema_version') == SCHEMA_VERSION and old['through'] >= period['through'] and (
                    old.get('sessions'), old.get('units')) == (period['sessions'], period['units']) and label not in stale):
                continue
            try:
                emitted_units = {row[0] for row in con.execute(
                    f'SELECT DISTINCT s.unit_key FROM sessions s WHERE {period_sql}=?', (label,))}
                carried, carried_units = never_seen(path, emitted_units)
                header = {'type': 'header', 'archive': {'format': 'session-history-archive', 'format_version': 1,
                          'name': f'Session history {label}',
                          'exported_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')},
                          'schema_version': SCHEMA_VERSION, 'archive_version': ARCHIVE_VERSION,
                          'month': label, 'sessions': period['sessions'], 'units': period['units'],
                          'through': period['through'],
                          **({'carried': sum(1 for line in carried if line.startswith('{"type":"session",'))}
                             if carried else {})}
                fd, temp = tempfile.mkstemp(prefix=f'.session-history-{label}-', suffix='.tmp', dir=folder)
                with os.fdopen(fd, 'wb') as raw:
                    with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as output:
                        def emit(value):
                            output.write((compact(value) + '\n').encode('utf-8'))
                        emit(header)
                        for line in carried_units:
                            output.write((line + '\n').encode('utf-8'))
                        for unit in con.execute(f"""SELECT u.* FROM units u WHERE u.unit_key IN
                            (SELECT s.unit_key FROM sessions s WHERE {period_sql}=?) ORDER BY u.unit_key""", (label,)):
                            emit({'type': 'unit', **dict(unit)})
                        for line in carried:  # never-seen conversations: kept exactly as the old image had them
                            output.write((line + '\n').encode('utf-8'))
                        for session in con.execute(f"""SELECT s.*,b.body,f.version AS facts_version,
                            f.body AS facts_body,f.sha256 AS facts_sha256 FROM sessions s JOIN bodies b ON b.key=s.key
                            LEFT JOIN facts f ON f.key=s.key WHERE {period_sql}=? ORDER BY s.key""", (label,)):
                            row = dict(session)
                            turns = json.loads(zlib.decompress(row.pop('body')))
                            facts = [row.pop(name) for name in ('facts_version', 'facts_body', 'facts_sha256')]
                            turn_rows = [dict(turn) for turn in con.execute(
                                f"SELECT {','.join(TURN_COLUMNS)} FROM session_turns WHERE key=? ORDER BY seq",
                                (row['key'],))]
                            # L-07: the decoded body is called turns; its row count is recovered by len on rebuild.
                            row['turns'] = turns
                            emit({'type': 'session', **row})
                            # The persisted V4 turn authorship, right after the session it belongs to.
                            emit({'type': 'session_turns', 'key': row['key'], 'rows': turn_rows})
                            if facts[1] is not None:
                                # The compact copy's telemetry rows, right after their session (rebuild pairs them).
                                emit({'type': 'facts', 'key': row['key'], 'version': facts[0], 'sha256': facts[2],
                                      'facts': json.loads(zlib.decompress(facts[1]))})
                    raw.flush()
                    os.fsync(raw.fileno())
                os.replace(temp, path)
                exported.append({'period': label, 'path': str(path), 'through': period['through'],
                                 'sessions': period['sessions'], 'units': period['units'], 'bytes': path.stat().st_size})
            except Exception as error:
                # The old image stays in place; no retry and no source/session rollback.
                failures.append({'period': label, 'reason': str(error)})
        con.commit()
    except BaseException:
        con.rollback()
        raise
    if exported:
        meta_set(con, 'last_export_at', now_ms())
    if stale & {item['period'] for item in exported}:
        meta_set(con, 'export_stale_periods', compact(sorted(stale - {item['period'] for item in exported})))
    return {'exported': exported, 'failures': failures}


class ExportIndex:
    """Per-run V3 index; an atomic replacement changes its inode/mtime/size signature.

    The index retains only keys, witnesses and hashes, never decoded conversations.
    It has no TTL or cap. verified still checks the current file signature each time.
    """

    def __init__(self, settings):
        self.settings, self.images = settings, {}

    def session(self, row):
        path = export_path(self.settings, row['created_at'])
        try:
            stat = path.stat()
        except FileNotFoundError:
            return 'export-missing', None
        except OSError:
            return 'export-stale', None
        signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        hit = self.images.get(path)
        if hit is None or hit[0] != signature:
            entries = {}
            try:
                with gzip.open(path, 'rt', encoding='utf-8') as source:
                    for line in source:
                        value = json.loads(line)
                        if value.get('type') == 'session':
                            entries[value['key']] = (value.get('witness'), value.get('body_sha256'))
            except (OSError, ValueError, KeyError, EOFError, UnicodeError, AttributeError):
                entries = {}
            self.images[path] = signature, entries
        return 'export-stale', self.images[path][1].get(row['key'])


# @beacon[
#   id=opc-history@valid_turns,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Canonical V1-V4 reduced-body validator (not a second reducer): dense ordered turns and tool stubs; V2 adds optional native id on turns/stubs; V3 adds user origins queued/steer/relay/synthetic and optional trailing end outcome; V4 adds optional closed author_kind and ordered in-bounds offset segments. Used by verified, rebuild and backfill so V1-V3 bodies stay valid.,
# ]
def valid_turns(turns):
    """The §3.4 shape of V1-V4 bodies, not a second reducer: dense ordered turns and tool entries (V2: optional ids;
    V3: the mid-turn and notice origins, and `end`; V4: optional author_kind and offset segments)."""
    if not isinstance(turns, list):
        return False
    for seq, value in enumerate(turns):
        if not isinstance(value, dict) or list(value)[:4] != ['seq', 'role', 'ts', 'text']:
            return False
        if type(value['seq']) is not int or value['seq'] != seq or value['role'] not in ('user', 'assistant'):
            return False
        if value['ts'] is not None and type(value['ts']) is not int or not isinstance(value['text'], str):
            return False
        optional = (('id', 'tools', 'model', 'effort', 'end', 'author_kind', 'segments') if value['role'] == 'assistant'
                    else ('id', 'origin', 'end', 'author_kind', 'segments'))
        if list(value)[4:] != [key for key in optional if key in value]:
            return False
        if 'id' in value and not native_id(value['id']):
            return False
        if 'origin' in value and value['origin'] not in (
                'task-notification', 'interrupt', 'shell', 'queued', 'steer', 'relay', 'synthetic'):
            return False
        if 'end' in value and not (isinstance(value['end'], str) and value['end']):
            return False
        if 'author_kind' in value and value['author_kind'] not in TURN_AUTHOR_KINDS:
            return False
        if 'segments' in value and not _valid_segments(value['segments'], len(value['text'])):
            return False
        if any(key in value and not isinstance(value[key], str) for key in ('model', 'effort')):
            return False
        if 'tools' in value:
            if not isinstance(value['tools'], list) or not value['tools']:
                return False
            for tool in value['tools']:
                if not isinstance(tool, dict) or list(tool) not in (['name', 'status', 'preview', 'child'],
                                                                    ['name', 'status', 'preview', 'child', 'id']):
                    return False
                if 'id' in tool and not native_id(tool['id']):
                    return False
                if not isinstance(tool['name'], str) or tool['status'] not in ('ok', 'error', 'unknown'):
                    return False
                if not isinstance(tool['preview'], str) or len(tool['preview']) > 120:
                    return False
                if tool['child'] is not None and not isinstance(tool['child'], str):
                    return False
    return True


class BodyUnreadable(ValueError):
    """A stored History body cannot be read, using the verifier's fixed reason vocabulary."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


_UNSET_BODY = object()


def stored_turns(con, key, *, _row=None, _inspect_text=None, _stored=_UNSET_BODY):
    """Return the row and validated turns through the one decoder, with every verifier check intact.

    The router may reuse its row from the same read transaction and inspect the hash-checked JSON text
    before parsing to narrow later search work. Neither private seam skips parsing, shape or count checks,
    and the returned row/turns are unchanged, including on a literal miss. Search may hand off a row and
    compressed body acquired on its one read snapshot; this same decoder still performs every check.
    """
    row = _row if _row is not None else con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone() if con else None
    if row is None:
        raise BodyUnreadable('not-archived')
    stored = con.execute('SELECT codec,body FROM bodies WHERE key=?', (key,)).fetchone() if _stored is _UNSET_BODY else _stored
    if stored is None:
        raise BodyUnreadable('body-missing')
    if type(row['archive_version']) is not int or not 1 <= row['archive_version'] <= ARCHIVE_VERSION:
        raise BodyUnreadable('version-unknown')
    if stored['codec'] != 'zlib-json':
        raise BodyUnreadable('body-corrupt')
    try:
        raw = zlib.decompress(stored['body'])
        if hashlib.sha256(raw).hexdigest() != row['body_sha256']:
            raise BodyUnreadable('body-corrupt')
        if _inspect_text is not None:
            _inspect_text(raw)
        turns = json.loads(raw)
        if not valid_turns(turns) or len(turns) != row['turns']:
            raise BodyUnreadable('body-corrupt')
    except (ValueError, zlib.error, TypeError, UnicodeError, AttributeError, RecursionError):
        raise BodyUnreadable('body-corrupt') from None
    return row, turns


def original_path(settings, row):
    """The existing full-original path, shared by restore and read-only conversation readers."""
    return Path(settings.originals_dir) / period_for(row['created_at']) / (row['key'].replace(':', '-') + '.tar.gz')


def conversation_rows(con, *, sid=None, prefix=False):
    """Main-conversation metadata for Claude, OpenCode or Neon, narrowed before source records are fetched.

    Exact ids use the existing backend/id index; search prefixes keep Python's case-sensitive startswith
    rule without SQL wildcard interpretation. No body is read; Claude subagents remain outside the reader.
    """
    sql = '''SELECT key,backend,id,kind,parent_key,title,created_at,last_at,archived_at,pruned_at,
        archive_version,program_core,notes_json,source_json FROM sessions
        WHERE NOT (backend='claude' AND instr(key,'/agent-') > 0)'''
    params = ()
    if sid is not None:
        if prefix:
            sql += ' AND substr(id,1,?)=?'
            params = (len(sid), sid)
        else:
            sql += ' AND backend=? AND id=?'
            params = ('claude' if sid.startswith('cc-') else 'antigravity' if sid.startswith('agy-') else 'opencode', sid)
    return con.execute(sql + ' ORDER BY key', params)


# @beacon[
#   id=opc-history@verified,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=The ONE trim gate: validates stored row/body/version/codec/hash/shape/count (stored_turns) and unparsable_lines == 0, recomputes the live witness (mapping FileNotFoundError and OpenCode HTTP 404 to source-gone, and swallowing any other live_witness exception to witness-changed), and when require_export=True (default; False in history_host_prune) checks ExportIndex witness and body_sha256.,
# ]
def verified(key, *, con=None, settings=None, sources=None, exports=None, require_export=True):
    """The §3.9 (ok, reason) gate: validate the whole body and recompute the whole live witness."""
    settings = settings or oc_history_settings.load()
    owned = con is None
    if owned:
        con = open_archive(settings.archive_path, readonly=True)
    try:
        try:
            row, turns = stored_turns(con, key)
        except BodyUnreadable as error:
            return False, error.reason
        try:
            notes = json.loads(row['notes_json']) if row['notes_json'] else {}
            if notes.get('unparsable_lines', 0):
                return False, 'body-incomplete'
        except (ValueError, zlib.error, TypeError, UnicodeError, AttributeError, RecursionError):
            return False, 'body-corrupt'
        sources = sources or Sources()
        try:
            witness = sources.live_witness(row)
        except FileNotFoundError:
            return False, 'source-gone'
        except oc_client.OpenCodeError as error:
            return False, 'source-gone' if error.status == 404 else 'witness-changed'
        except Exception:
            return False, 'witness-changed'
        if witness != row['witness']:
            return False, 'witness-changed'
        if require_export:
            reason, exported = (exports or ExportIndex(settings)).session(row)
            if exported != (row['witness'], row['body_sha256']):
                return False, reason
        return True, 'ok'
    finally:
        if owned and con is not None:
            con.close()


def verify_archive(con, settings, *, sources=None, program=None, keys=None):
    sources, exports = sources or Sources(), ExportIndex(settings)
    selected = list(keys) if keys else [r['key'] for r in con.execute(
        'SELECT key FROM sessions' + (' WHERE program_core=?' if program else '') + ' ORDER BY key',
        (program,) if program else ())] if con else []
    rows, reasons = [], {}
    for key in selected:
        ok, reason = verified(key, con=con, settings=settings, sources=sources, exports=exports)
        rows.append({'key': key, 'ok': ok, 'reason': reason})
        reasons[reason] = reasons.get(reason, 0) + 1
    return {'sessions': rows, 'reasons': reasons, 'total': len(rows), 'metrics': vars(sources.metrics)}


















# N1's live restore measurement slot (P4 §6.1): None until measured, overridden by host reinstate/health booleans.


def _neon_card1(card_or_answer, *, store_identity=None):
    """Project a Neon stored card row or `card` operation answer into seam 1's card/1."""
    if not isinstance(card_or_answer, dict):
        return None
    if card_or_answer.get('format') == 'card/1':
        return card_or_answer
    import session_card
    if 'card' in card_or_answer and 'execution_id' not in card_or_answer:
        body = card_or_answer.get('card') or {}
        return session_card.from_neon_body(
            body,
            version=card_or_answer.get('version'),
            card_version=card_or_answer.get('card_version'),
            card_pending=bool(card_or_answer.get('card_pending')),
            store_identity=card_or_answer.get('store') or store_identity,
        )
    return session_card.from_neon_body(
        card_or_answer,
        version=card_or_answer.get('version'),
        card_version=card_or_answer.get('card_version'),
        card_pending=bool(card_or_answer.get('card_pending')),
        store_identity=store_identity,
    )


def _neon_forgotten(card_or_answer):
    """Return 'complete', 'pending', or None for a Neon card, card-operation answer, or record (P4 §6.1 N1.2)."""
    if not isinstance(card_or_answer, dict):
        return None
    if 'card' in card_or_answer and 'execution_id' not in card_or_answer:
        if card_or_answer.get('card_pending'):
            return None
        ver, cver = card_or_answer.get('version'), card_or_answer.get('card_version')
        if type(ver) is int and type(cver) is int and cver < ver:
            return None
        body = card_or_answer.get('card')
        if not isinstance(body, dict):
            return None
    else:
        if card_or_answer.get('card_pending'):
            return None
        ver, cver = card_or_answer.get('version'), card_or_answer.get('card_version')
        if type(ver) is int and type(cver) is int and cver < ver:
            return None
        body = card_or_answer
    top = body.get('forgotten')
    c1 = body.get('card1') if isinstance(body.get('card1'), dict) else None
    c1_f = c1.get('forgotten') if c1 else None
    if not top and not c1_f:
        return None
    pending = bool(body.get('forget_pending'))
    if isinstance(top, dict) and top.get('pending'):
        pending = True
    if isinstance(c1_f, dict) and c1_f.get('pending'):
        pending = True
    return 'pending' if pending else 'complete'


def _neon_closed_with_proof(card_or_answer, *, store_identity=None):
    """P4 §6.1 / seam 7 [binding]: current card/1 (not writer.behind/stalled), process.state=='absent',
    process.absence_proved is True, and close.state != 'closing'."""
    c1 = _neon_card1(card_or_answer, store_identity=store_identity)
    if not isinstance(c1, dict) or c1.get('format') != 'card/1':
        return False
    writer = c1.get('writer') if isinstance(c1.get('writer'), dict) else {}
    if writer.get('behind') is True or writer.get('stalled') is True:
        return False
    if type(c1.get('generation')) is not int:
        return False
    process = c1.get('process') if isinstance(c1.get('process'), dict) else {}
    close = c1.get('close') if isinstance(c1.get('close'), dict) else {}
    return (process.get('state') == 'absent'
            and process.get('absence_proved') is True
            and close.get('state') != 'closing')


def _neon_live(card_or_answer, *, store_identity=None):
    """True when Neon's card/1 phase reports active or waiting work."""
    import session_card
    c1 = _neon_card1(card_or_answer, store_identity=store_identity)
    if not isinstance(c1, dict):
        return False
    return session_card.phase(c1) in session_card.LIVE_PHASES


def _neon_ended(card_or_answer, *, store_identity=None):
    """True only when Neon's current generation is closed with proof on seam 1."""
    return _neon_closed_with_proof(card_or_answer, store_identity=store_identity)


def _neon_closed_at_setup(card_or_answer, *, store_identity=None):
    """True when card/1's close decider is the collector's attested setup_failed.

    The host writes that decider only when setup fails before its native prompt writer runs
    (``start_failure.never_written``), so such a session never had a transcript to capture.
    """
    c1 = _neon_card1(card_or_answer, store_identity=store_identity)
    close = c1.get('close') if isinstance(c1, dict) and isinstance(c1.get('close'), dict) else {}
    decider = close.get('decider') if isinstance(close.get('decider'), dict) else {}
    return (decider.get('kind'), decider.get('ref'), decider.get('attested')) == ('collector', 'setup_failed', True)














def _neon_read_original(manifest, members, mtimes, names, damaged, missing, version):
    """Validate and decode a Neon full original: format 2's agy-meta.json, or a read-only format 1."""
    import uuid
    key, ident = manifest['key'], manifest['id']
    host_uuid = ident.removeprefix('agy-')
    try:
        if str(uuid.UUID(host_uuid)) != host_uuid:
            damaged('Antigravity id is not a canonical agy- UUID')
    except ValueError:
        damaged('Antigravity id is not a canonical agy- UUID')

    def safe_native(value):
        return (isinstance(value, str) and bool(value) and '/' not in value and '\\' not in value
                and value not in ('.', '..'))

    def native_allowed(name, native_id):
        parts = name.split('/')
        conv_allowed = {native_id + suffix for suffix in ('.db', '.db-wal', '.db-shm')} if native_id else set()
        return (
            (bool(native_id) and parts[0] == 'native' and len(parts) == 3
             and parts[1] == 'conversations' and parts[2] in conv_allowed)
            or (bool(native_id) and parts[0] == 'native' and len(parts) >= 4
                and parts[1] == 'brain' and parts[2] == native_id)
            or (bool(native_id) and parts == ['native', 'annotations', native_id + '.pbtxt'])
        )

    def run_allowed(name):
        parts = name.split('/')
        return len(parts) >= 3 and parts[0] == 'run' and parts[1] == host_uuid

    if version == 2:
        if 'agy-meta.json' not in members:
            missing('agy-meta.json')
        try:
            meta = json.loads(members['agy-meta.json'])
        except ValueError:
            damaged('agy-meta.json is not JSON')
        if not isinstance(meta, dict):
            damaged('agy-meta.json is not an object')
        if meta.get('execution_id') != ident or meta.get('host_uuid') != host_uuid:
            missing('agy-meta.json execution_id/host_uuid equal to manifest id')
        native_id = meta.get('native_session_id')
        if native_id is not None and native_id != '' and not safe_native(native_id):
            damaged('invalid native_session_id in agy-meta.json')
        if not isinstance(meta.get('labels') or {}, dict):
            damaged('invalid labels in agy-meta.json')
        if any(meta.get(field) is not None and not isinstance(meta[field], str) for field in ('run_dir', 'cwd')):
            damaged('invalid run_dir or cwd in agy-meta.json')
        for name in names:
            if not (name in ('agy-meta.json', 'native-index.json') or run_allowed(name)
                    or native_allowed(name, native_id or None)):
                damaged('invalid Antigravity member ' + name)
        witnesses = manifest.get('witnesses')
        if not isinstance(witnesses, dict) or key not in witnesses:
            missing('manifest witnesses for the main key')
        return {'manifest': manifest, 'members': members, 'mtimes': mtimes,
                'record': meta, 'records': [], 'events': [],
                'run_folder': any(name.startswith('run/' + host_uuid + '/') for name in names),
                'native_files': [name for name in names if name.startswith('native/')]}

    if 'agy-records.json' not in members:
        missing('agy-records.json')
    if 'agy-events.json' not in members:
        missing('agy-events.json')
    records_rows = json.loads(members['agy-records.json'])
    events_rows = json.loads(members['agy-events.json'])
    if not isinstance(records_rows, list) or any(
            not isinstance(r, dict) or not isinstance(r.get('kind'), str)
            or not isinstance(r.get('record_key'), str) or 'body' not in r for r in records_rows):
        missing('agy-records.json list of {kind, record_key, body}')
    if not isinstance(events_rows, list) or any(
            not isinstance(e, dict) or type(e.get('seq')) is not int
            or type(e.get('generation')) is not int or not isinstance(e.get('kind'), str)
            or 'body' not in e for e in events_rows):
        missing('agy-events.json list of {seq, generation, time, kind, body}')
    exec_rows = [r for r in records_rows if r['kind'] == 'execution' and r['record_key'] == '']
    if len(exec_rows) != 1 or not isinstance(exec_rows[0]['body'], dict):
        missing('execution record row in agy-records.json')
    record = exec_rows[0]['body']
    if record.get('execution_id') != ident or record.get('host_uuid') != host_uuid:
        missing('execution record execution_id/host_uuid equal to manifest id')
    native_id = record.get('native_session_id')
    if native_id is not None and native_id != '' and not (isinstance(native_id, str) and native_id and '/' not in native_id and '\\' not in native_id and native_id not in ('.', '..')):
        damaged('invalid native_session_id in execution record')
    conv_allowed = ({native_id + s for s in ('.db', '.db-wal', '.db-shm')} if native_id else set())
    for name in names:
        parts = name.split('/')
        allowed = (
            name in ('agy-records.json', 'agy-events.json', 'agy-cut.json', 'native-index.json')
            or (len(parts) >= 3 and parts[0] == 'run' and parts[1] == host_uuid)
            or (bool(native_id) and parts[0] == 'native' and len(parts) == 3
                and parts[1] == 'conversations' and parts[2] in conv_allowed)
            or (bool(native_id) and parts[0] == 'native' and len(parts) >= 4
                and parts[1] == 'brain' and parts[2] == native_id)
            or (bool(native_id) and parts == ['native', 'annotations', native_id + '.pbtxt'])
        )
        if not allowed:
            damaged('invalid Antigravity member ' + name)
    witnesses = manifest.get('witnesses')
    if not isinstance(witnesses, dict) or key not in witnesses:
        missing('manifest witnesses for the main key')
    return {
        'manifest': manifest, 'members': members, 'mtimes': mtimes,
        'record': record, 'records': records_rows, 'events': events_rows,
        'run_folder': any(name.startswith('run/' + host_uuid + '/') for name in names),
        'native_files': [name for name in names if name.startswith('native/')],
    }


























# Session ids a program's own state may name: a Claude id whole or by its first 8 hex, a bare native UUID, an OpenCode
# id whole or by a prefix of at least 8 characters after ses_.


























class OriginalUnusable(ValueError):
    """An original is damaged, or lacks material a restore needs (a HALT)."""

    def __init__(self, kind, reason):
        self.kind, self.reason = kind, reason
        super().__init__(kind + ': ' + reason)


# @beacon[
#   id=opc-history@read_original,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Read a full original without extracting: unique regular members, exact manifest sizes and hashes, runtime paths and restore fields. Neon admits format 2 (agy-meta.json) and still reads frozen format-1 archives; every other backend is format 1. Native-only and aside originals retain their recorded own-file paths and derived index snapshot. Claude requires its prompt only when a run folder was archived. Damaged and missing remain distinct answers.,
# ]
def read_original(path):
    """Return manifest, member bytes/mtimes and parsed native data; never extract or write."""
    path = Path(path)

    def damaged(reason):
        raise OriginalUnusable('damaged', str(path) + ': ' + reason)

    def missing(reason):
        raise OriginalUnusable('missing', str(path) + ': ' + reason)

    try:
        members, mtimes = {}, {}
        with tarfile.open(path, 'r:gz') as tar:
            for member in tar:
                if not member.isfile() or member.name in members:
                    damaged('non-regular or duplicate member ' + member.name)
                parts = member.name.split('/')
                if member.name.startswith('/') or any(p in ('', '.', '..') for p in parts):
                    damaged('invalid member path ' + member.name)
                members[member.name] = tar.extractfile(member).read()
                mtimes[member.name] = member.mtime
        manifest = json.loads(members.get('manifest.json', b'null'))
        if not isinstance(manifest, dict) or manifest.get('format') != 'session-history-original':
            damaged('not a session-history-original')
        version = manifest.get('format_version')
        if (type(version) is not int or version not in (1, 2)
                or (version == 2 and manifest.get('backend') != 'antigravity')):
            damaged('unsupported format_version (1, or 2 for Antigravity)')
        key, backend, ident = (manifest.get(k) for k in ('key', 'backend', 'id'))
        native_only = backend in ('antigravity-native', 'antigravity-aside')
        if backend not in ('opencode', 'claude', 'antigravity', 'antigravity-native', 'antigravity-aside') or not isinstance(ident, str) or (
                '/' in ident or ident in ('', '.', '..') or key != backend + ':' + ident or
                (not native_only and path.name != key.replace(':', '-') + '.tar.gz')):
            damaged('key, backend, id and filename disagree')
        if (backend == 'opencode' and not ident.startswith('ses_')
                or backend == 'claude' and not ident.startswith('cc-')
                or backend == 'antigravity' and not ident.startswith('agy-')):
            damaged('id does not belong to its backend')
        files = manifest.get('files')
        if not isinstance(files, list) or not all(isinstance(f, dict) and isinstance(f.get('name'), str) for f in files):
            damaged('invalid files manifest')
        names = [f['name'] for f in files]
        if len(set(names)) != len(names) or 'manifest.json' in names or set(members) != set(names) | {'manifest.json'}:
            damaged('member set differs from files manifest')
        for f in files:
            data = members[f['name']]
            if len(data) != f.get('bytes') or hashlib.sha256(data).hexdigest() != f.get('sha256'):
                damaged('size or SHA-256 mismatch: ' + f['name'])
        if native_only:
            import uuid
            if str(uuid.UUID(ident)) != ident:
                damaged('native id is not a canonical UUID')
            for name in names:
                parts = name.split('/')
                allowed = (
                    backend == 'antigravity-aside' and parts[0] == 'aside' and len(parts) >= 5
                    and parts[2] == ident
                ) or (backend == 'antigravity-native' and (
                    name == 'native-index.json'
                    or parts == ['native', 'annotations', ident + '.pbtxt']
                    or len(parts) == 3 and parts[:2] == ['native', 'conversations']
                       and parts[2] in {ident + suffix for suffix in ('.db', '.db-wal', '.db-shm')}
                    or len(parts) >= 4 and parts[:3] == ['native', 'brain', ident]))
                if not allowed:
                    damaged('invalid native member ' + name)
            if backend == 'antigravity-native' and 'native-index.json' not in members:
                missing('native-index.json')
            return {'manifest': manifest, 'members': members, 'mtimes': mtimes,
                    'native_files': [name for name in names if name.startswith('native/')]}
        if backend == 'antigravity':
            return _neon_read_original(manifest, members, mtimes, names, damaged, missing, version)
        if backend == 'opencode':
            if set(names) != {'session.json', 'messages.json'}:
                damaged('OpenCode needs exactly session.json and messages.json')
            info, messages = json.loads(members['session.json']), json.loads(members['messages.json'])
            if not isinstance(info, dict) or info.get('id') != ident:
                missing('session.json id equal to manifest id')
            if not isinstance(info.get('location'), dict) or not info['location'].get('directory'):
                missing('session.json location.directory')
            if not isinstance(messages, list) or any(not isinstance(m, dict) or not m.get('id') or not m.get('type') for m in messages):
                missing('messages.json list with id and type on every message')
            return {'manifest': manifest, 'members': members, 'mtimes': mtimes, 'info': info, 'messages': messages}
        native = ident.removeprefix('cc-')
        for name in names:
            parts = name.split('/')
            allowed = name == 'host-record.json' or (
                len(parts) >= 3 and parts[0] == 'run' and parts[1] == native) or (
                parts[0] == 'projects' and len(parts) >= 3 and (
                    len(parts) == 3 and parts[2] == native + '.jsonl' or
                    len(parts) >= 4 and parts[2] == native))
            if not allowed:
                damaged('invalid Claude member ' + name)
        record = json.loads(members.get('host-record.json', b'null'))
        if not isinstance(record, dict):
            missing('host-record.json')
        for field in ('native_uuid', 'execution_id', 'generation', 'cwd'):
            if field not in record or record[field] is None:
                missing('host-record.json ' + field)
        if record['native_uuid'] != native or record['execution_id'] != ident:
            missing('host-record.json native_uuid/execution_id equal to manifest id')
        witnesses = manifest.get('witnesses')
        if not isinstance(witnesses, dict) or key not in witnesses:
            missing('manifest witnesses for the main key')
        transcripts = {}
        for witness_key, witness in witnesses.items():
            if witness_key != key and not witness_key.startswith(key + '/agent-'):
                damaged('witness belongs to another conversation: ' + witness_key)
            if witness.get('kind') != 'claude-transcript':
                continue
            suffix = (native + '.jsonl' if witness_key == key else
                      native + '/subagents/' + witness_key.split('/')[-1] + '.jsonl')
            matches = [n for n in names if n.startswith('projects/') and '/'.join(n.split('/')[2:]) == suffix]
            if len(matches) != 1:
                missing('transcript for ' + witness_key)
            transcripts[matches[0]] = witness
        # A run folder already gone when the conversation was trimmed is archived without one: only an original
        # that holds the run folder must hold its prompt.
        run_folder = any(name.startswith('run/' + native + '/') for name in names)
        if record.get('run_dir') and run_folder:
            prompt = 'run/' + native + '/' + Path(record['run_dir']).name + '/prompt.md'
            if prompt not in members:
                missing(prompt)
        return {'manifest': manifest, 'members': members, 'mtimes': mtimes, 'record': record,
                'transcripts': transcripts, 'run_folder': run_folder}
    except OriginalUnusable:
        raise
    except (OSError, EOFError, tarfile.TarError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        damaged(str(error))


def _restore_key(key):
    """The command accepts native ids or archive keys; a Claude agent names its main original."""
    if key.startswith('ses_'):
        key = 'opencode:' + key
    elif key.startswith('cc-'):
        key = 'claude:' + key
    elif key.startswith('agy-'):
        key = 'antigravity:' + key
    if key.startswith('claude:cc-'):
        return key.split('/')[0]
    if key.startswith('opencode:ses_') and '/' not in key:
        return key
    if key.startswith('antigravity:agy-') and '/' not in key:
        return key
    if key.startswith('antigravity-native:'):
        import uuid
        native = key.removeprefix('antigravity-native:')
        if str(uuid.UUID(native)) == native:
            return key
    raise ValueError('KEY must be opencode:ses_…, claude:cc-…, antigravity:agy-… or antigravity-native:UUID (native ids also work)')




















def print_trim_plan(plan, *, dry_run=True):
    """One grouped account, with one standalone star-store line while R4 holds all programs."""
    summary, sizes = plan['summary'], plan['summary']['bytes']
    loose = sum(bool(r.get('eligible')) for r in plan['freestanding'])
    print(('DRY RUN — nothing deleted. ' if dry_run else '') + f"{summary['sessions']} conversations in {summary['programs']} programs"
          + (f" and {loose} of no program" if loose else '') + " would leave the live stores.")
    print(f"A sealed program's conversations go together {plan['trim_sealed_days']:g} days after its seal and no earlier than 7 days after Keep-rule activation, with nothing live or waiting and no Keep, program ★ or #oc-persist (session stars do not hold a sealed program). New programs are not starred automatically. "
          f"In a program that is not sealed, a conversation goes once ended and idle {plan.get('trim_program_idle_days', 7):g} days before the program's own newest activity (a program waking after a longer quiet spell is measured as it was before it woke, for its first {plan.get('trim_program_idle_days', 7):g} days), unless the program still needs it: named, or its socket named, by its root note or ConductorState, its newest Conductor, a pre-pass, fork or seat base, a relay series leg, a ## PARTIAL socket, waited on or session-starred (a program ★ does not hold it); anything unreadable holds the program. "
          f"A conversation of no program goes once ended and idle for {plan.get('trim_freestanding_days', 7):g} days, unless starred, waited on, a parked seat base or a current Manager, sub-session or standing agent (oc.sh managers); older Managers go too. Every removed conversation must be archived, unchanged and backed up.")
    print(f"Automatic trimming is {'on' if plan['trim_enabled'] else 'OFF'}. Switching it on is Dan's decision, carried out by the Manager.")
    if plan['stars']['state'] != 'ok':
        print(f"★ store {plan['stars']['state']}: {plan['stars']['path']}")
    for backend, count in summary['backends'].items():
        print(f"{backend}: {count} conversations.")
    print('Estimated bytes: ' + ', '.join(f'{name}: {size:,}' for name, size in sizes.items()) + '.')
    print('OpenCode estimates are archive raw_bytes, not measured database pages.')
    print('File estimates include transcript, subagent and run-folder bytes.')
    print('Database files do not shrink: deleted pages are reused; no VACUUM.')
    originals = plan['originals']
    print(f"Full originals: {originals['files']} compressed files would be written to {originals['dir']}/YYYY-MM/ and read back before their conversations are deleted; a conversation whose original cannot be written stays live.")
    for group in plan['programs']:
        counts = Counter(r['backend'] for r in group['sessions'] if r.get('eligible'))
        if group.get('eligible_at') is not None:
            date = datetime.fromtimestamp(group['eligible_at'] / 1000, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
            print(f"  Eligibility date — {group['name']} [ap:{group['core']}]: {date}; "
                  f"{len(group['sessions'])} known conversations"
                  + (f"; held: {group['exclusion']['reason']}" if group.get('exclusion') else '') + '.')
        if counts:
            measured = ''
            if group.get('unsealed') and group.get('newest_activity'):
                day = datetime.fromtimestamp(group['newest_activity'] / 1000, timezone.utc).strftime('%Y-%m-%d')
                woke = group.get('woke')
                measured = (f" (not sealed; measured from its newest activity, {day}" + (
                    f", from before it woke on {datetime.fromtimestamp(woke['woke_at'] / 1000, timezone.utc):%Y-%m-%d}"
                    if woke else '') + ')')
            print(f"  Would trim {group['name']} [ap:{group['core']}]{measured}: "
                  + ', '.join(f'{n} {backend}' for backend, n in sorted(counts.items())))
    counts = Counter(r['backend'] for r in plan['freestanding'] if r.get('eligible'))
    if counts:
        print('  Would trim conversations of no program: ' + ', '.join(f'{n} {backend}' for backend, n in sorted(counts.items())))
    gone = Counter()
    for rule in ('R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7'):
        grouped = {}
        for group in plan['programs'] + [{'name': 'Freestanding', 'core': None, 'sessions': plan['freestanding']}]:
            for row in group['sessions']:
                if row.get('rule') == rule:
                    name = group['name'] + (f" [ap:{group['core']}]" if group['core'] else '')
                    if (rule, row['reason']) == ('R7', 'source-gone'):
                        gone[name] += 1  # trimmed earlier (or removed by hand): nothing is kept live
                        continue
                    grouped.setdefault(row['reason'], Counter())[name] += 1
            if not group['sessions'] and (group.get('exclusion') or {}).get('rule') == rule:
                grouped.setdefault(group['exclusion']['reason'], Counter())[group['name'] + f" [ap:{group['core']}] (no known members)"] += 0
        for reason, programs in grouped.items():
            print(f"  Kept — {rule}: {reason}: {sum(programs.values())} known conversations; " + '; '.join(f'{name} ({n})' for name, n in programs.items()))
    if gone:
        print(f"  Already gone from the live stores (in 📦 History): {sum(gone.values())} conversations "
              f"({len(gone)} program{'' if len(gone) == 1 else 's'}).")
    print('Cheap exclusions use known archive/OpenCode members; a sealed program\'s Claude members are enumerated only after the ledger-age and seal-state checks; Workflowy is read for a program not sealed only when it has a candidate.')
    print('OpenCode legacy copies: ' + plan['legacy_copies'] + '.')
    for failure in plan['source_failures']:
        print(f"  Source unavailable — {failure['source']}: {failure['reason']}; affected conversations stay.")
    check = summary['checks']
    print(f"Check: {check['managers']} Managers · {check['unsealed_programs']} unsealed programs · {check['held_units']} held units (Keep, program ★ or session ★, informational) · {check['unverified_sessions']} unverified sessions among the eligible.")



def _print_restore(result):
    for item in result['conversations']:
        label = {'already-restored': 'already restored',
                 'waiting-for-host-restart': "waiting for the Claude host's restart:"}.get(item['outcome'], item['outcome'])
        print(label + ' ' + item['key'] + (': ' + item['detail'] if item['detail'] else ''))
    print(compact(result))






# @beacon[
#   id=opc-history@rebuild,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Rebuild from backups alone: verify canonical body hashes, recover counts from turns arrays, apply the same v3 metadata rules to v1-v3 images (closed lowercase role, Manager ordinals, subagent flags, native id) and retain newest session/unit images across periods, each with the compact-copy facts and session_turns rows that followed it (hash-checked; an old backup has none); restore the period inventory including empty images so later exports still heal them. Required meta is initialized and a complete temporary database replaces the target, or (replace=False, the missing-archive seed) is linked in only while no archive exists.,
# ]
def rebuild(folder, target, *, replace=True):
    """Restore rows and period inventory from exports alone, with no live source reads.

    replace=False never overwrites: the finished database is linked in only if the target is still absent
    (another writer that seeded it first wins, and this copy is discarded); the answer then says seeded False."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix='.history-rebuild-', suffix='.sqlite3', dir=target.parent)
    os.close(fd)
    con, files = open_archive(temp), 0
    try:
        con.execute('BEGIN IMMEDIATE')
        for path in sorted(Path(folder).glob('session-history-*.jsonl.gz')):
            files += 1
            accepted = None   # the session image just restored: only its own facts line follows it in
            with gzip.open(path, 'rt', encoding='utf-8') as source:
                for line in source:
                    value = json.loads(line)
                    kind = value.pop('type')
                    if kind == 'header':
                        _remember_export_periods(con, [value['month']])
                        continue
                    if kind == 'facts':
                        raw = compact(value.get('facts'), sort_keys=True).encode('utf-8')
                        if value.get('key') != accepted or hashlib.sha256(raw).hexdigest() != value.get('sha256'):
                            continue   # an older image's copy, or a damaged one: the body is what rebuild guarantees
                        _upsert(con, 'facts', FACTS_COLUMNS, {'key': accepted, 'version': value.get('version') or 1,
                                'codec': 'zlib-json', 'body': zlib.compress(raw, 6), 'sha256': value['sha256']})
                        continue
                    if kind in ('session_turn', 'session_turns'):
                        if value.get('key') == accepted:
                            rows = value.get('rows') if isinstance(value.get('rows'), list) else [value]
                            con.executemany(
                                f"INSERT OR REPLACE INTO session_turns ({','.join(TURN_COLUMNS)}) "
                                f"VALUES ({','.join('?' for _ in TURN_COLUMNS)})",
                                [tuple(row.get(name) for name in TURN_COLUMNS) for row in rows])
                        continue
                    accepted = None
                    if kind == 'unit':
                        previous = con.execute('SELECT archived_at FROM units WHERE unit_key=?',
                                               (value['unit_key'],)).fetchone()
                        if previous is None or previous[0] < value['archived_at']:
                            _upsert(con, 'units', UNIT_COLUMNS, value)
                    elif kind == 'session':
                        turns = value['turns']
                        raw = compact(turns).encode('utf-8')
                        if not valid_turns(turns) or hashlib.sha256(raw).hexdigest() != value['body_sha256']:
                            raise ValueError(f"{path.name}: body hash/shape mismatch for {value['key']}")
                        previous = con.execute('SELECT archived_at,pruned_at FROM sessions WHERE key=?',
                                               (value['key'],)).fetchone()
                        incoming = max(value['archived_at'], value.get('pruned_at') or 0)
                        if previous and max(previous['archived_at'], previous['pruned_at'] or 0) >= incoming:
                            continue
                        embedded = value.pop('session_turns', None)
                        value = _prepare_session_row(value, migration=True)
                        compressed = zlib.compress(raw, 6)
                        value['turns'], value['body_bytes'] = len(turns), len(compressed)
                        _upsert(con, 'sessions', SESSION_COLUMNS, value)
                        _upsert(con, 'bodies', ('key', 'codec', 'body'),
                                {'key': value['key'], 'codec': 'zlib-json', 'body': compressed})
                        con.execute('DELETE FROM facts WHERE key=?', (value['key'],))   # an older image's copy
                        con.execute('DELETE FROM session_turns WHERE key=?', (value['key'],))
                        if isinstance(embedded, list):
                            con.executemany(
                                f"INSERT OR REPLACE INTO session_turns ({','.join(TURN_COLUMNS)}) "
                                f"VALUES ({','.join('?' for _ in TURN_COLUMNS)})",
                                [tuple(row.get(name) for name in TURN_COLUMNS) for row in embedded])
                        accepted = value['key']
        con.commit()
        counts = {table: con.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                  for table in ('sessions', 'units', 'bodies')}
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()
    with open(temp, 'rb') as source:
        os.fsync(source.fileno())
    if replace:
        os.replace(temp, target)
    else:
        try:
            os.link(temp, target)
        except FileExistsError:
            return {'files': files, **counts, 'path': str(target), 'seeded': False}
        finally:
            os.unlink(temp)
    return {'files': files, **counts, 'path': str(target), 'bytes': target.stat().st_size}


# @beacon[
#   id=opc-history@seed_missing,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The missing-archive guard: before any writer opens (and so creates) the archive, a missing archive.sqlite3 is rebuilt from the monthly backups in export_dir through rebuild (linked in only while still absent), so a sweep never archives into an empty database and rewrites the backups from what is still live. No backups: nothing to seed (a first run). A bad backup raises, so the writer never starts empty over it.,
# ]
def seed_missing(settings):
    """Seed a missing archive from its backups; None when it exists or there is nothing to seed."""
    path = Path(settings.archive_path)
    if str(settings.archive_path) == ':memory:' or path.exists():
        return None
    if not any(Path(settings.export_dir).glob('session-history-*.jsonl.gz')):
        return None
    result = rebuild(settings.export_dir, path, replace=False)
    history_log('missing archive seeded from its backups before writing ' + compact(result), settings)
    return result


# @beacon[
#   id=opc-history@status,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read-only status summary from archive.sqlite3 counts/sizes/meta keys plus monthly export jsonl.gz and full-originals period tar.gz globs, with no live source reads.,
# ]
def status(settings):
    con = open_archive(settings.archive_path, readonly=True)
    try:
        files = sorted(Path(settings.export_dir).glob('session-history-*.jsonl.gz'))
        originals = sorted(Path(settings.originals_dir).glob('*/*.tar.gz'))
        captured_at, captured = meta_get(con, 'last_capture_at'), meta_get(con, 'last_capture')
        capture_age = round((now_ms() - int(captured_at)) / 60000, 1) if captured_at else None
        capture_state = ('never' if capture_age is None else 'stale' if capture_age > CAPTURE_STALE_MINUTES
                         else 'failed' if json.loads(captured or '{}').get('state') != 'ok' else 'ok')
        return {'status': 'complete' if con else 'empty',
                'capture_state': capture_state, 'capture_age_minutes': capture_age,
                'last_capture_at': captured_at, 'last_capture': captured,
                'settings': {k: v for k, v in vars(settings).items() if k != 'problems'},
                'problems': list(settings.problems), 'archive_path': settings.archive_path,
                'log': str(Path(settings.archive_path).parent / 'history.log'),
                'archive_bytes': Path(settings.archive_path).stat().st_size if con else 0,
                'sessions': con.execute('SELECT count(*) FROM sessions').fetchone()[0] if con else 0,
                'units': con.execute('SELECT count(*) FROM units').fetchone()[0] if con else 0,
                'raw_bytes': con.execute('SELECT coalesce(sum(raw_bytes),0) FROM sessions').fetchone()[0] if con else 0,
                'body_bytes': con.execute('SELECT coalesce(sum(body_bytes),0) FROM sessions').fetchone()[0] if con else 0,
                'exports': len(files), 'export_bytes': sum(p.stat().st_size for p in files),
                'originals': len(originals), 'originals_bytes': sum(p.stat().st_size for p in originals),
                'last_sweep_at': meta_get(con, 'last_sweep_at'), 'last_sweep': meta_get(con, 'last_sweep'),
                'last_trim_at': meta_get(con, 'last_trim_at'), 'last_trim': meta_get(con, 'last_trim'),
                'keep_rule_since': meta_get(con, 'keep_rule_since'), 'keep_rule_card_at': meta_get(con, 'keep_rule_card_at'),
                'last_export_at': meta_get(con, 'last_export_at'),
                'seals_backfilled_at': meta_get(con, 'seals_backfilled_at')}
    finally:
        if con:
            con.close()


# @beacon[
#   id=opc-history@junk,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=oc.sh history junk feature-detects Host.forget, starts exact empty-sid row cleanup (waiting out a host restart during capability read and admission), and polls Host.health['forget'] every 0.5 s until complete/failed or interrupted; an older host gets a Manager-restart message with no fallback deletion.,
# ]
def junk():
    """Monitor host-owned cleanup; interruption stops this reader, never the job. Starting it is an explicit control
    (§10.3), so its capability read and admission wait out a host restart; the progress read stays a fast observer."""
    from oc_backend import HostConnection, SeatError, host_socket, report
    needs_restart = "Claude host needs its guarded restart (by the Manager) before history junk."
    try:
        host = HostConnection(host_socket())
        if 'forget' not in host.call('health', wait=True).get('implemented', []):
            print(needs_restart, flush=True)
            return 1
        try:
            admission = host.call('forget', empty_sid=True, wait=True)
        except SeatError as error:
            from claude_headless.errors import UNKNOWN_METHOD
            if error.code != UNKNOWN_METHOD or error.lost:
                raise
            print(needs_restart, flush=True)
            return 1
        print(compact(admission), flush=True)
        while True:
            progress = host.call('health', wait=False)['forget']
            print(compact({'forget': progress}), flush=True)
            if progress['status'] in ('complete', 'failed'):
                return int(progress['status'] == 'failed')
            time.sleep(.5)  # progress display cadence only; never throttles deletion on the host
    except KeyboardInterrupt:
        print('Monitoring interrupted; deletion continues on the host.', flush=True)
        return 130
    except SeatError as error:
        return report(error)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    verbs = cli.add_subparsers(dest='verb', required=True)
    arch = verbs.add_parser('archive', help='archive selected conversations (sources are read only)')
    select = arch.add_mutually_exclusive_group()
    select.add_argument('--program')
    select.add_argument('--idle', type=float, metavar='HOURS')
    select.add_argument('--all', action='store_true')
    select.add_argument('--session', nargs='+', action='extend', dest='sessions')
    arch.add_argument('--dry-run', action='store_true')
    verify = verbs.add_parser('verify', help='the V1-V3 gate, with a reason for every selected session')
    select = verify.add_mutually_exclusive_group()
    select.add_argument('--all', action='store_true')
    select.add_argument('--program')
    select.add_argument('--session', nargs='+', action='extend', dest='sessions')
    export = verbs.add_parser('export', help='publish missing or stale complete backup periods')
    select = export.add_mutually_exclusive_group()
    select.add_argument('--all', action='store_true')
    select.add_argument('--month', help='UTC YYYY-MM (the whole year at year grain)')
    restore = verbs.add_parser('rebuild', help='rebuild from the backup files alone')
    restore.add_argument('--from-exports', required=True)
    restore.add_argument('--to', required=True)
    native = verbs.add_parser('restore', help='restore a full original as a live conversation with its native ids')
    native.add_argument('key', type=_restore_key, metavar='KEY')
    verbs.add_parser('status', help='counts, sizes, last runs, capture timer and settings problems; no source reads')
    verbs.add_parser('migrate', help='run the one-time metadata-only v2 to v3 archive migration (writer, fast)')
    turns = verbs.add_parser('backfill-turns', help='populate V4 turn authorship for older rows, bounded and offline')
    turns.add_argument('--batch', type=int, default=50, help='sessions per write transaction, not a total cap')
    turns.add_argument('--max-seconds', type=float, default=None, help='stop after this many seconds')
    turns.add_argument('--rewrite-bodies', action='store_true', help='also rewrite each stored body as V4 turns')
    verbs.add_parser('sweep', help='archive changed idle conversations and publish backups in the background')
    verbs.add_parser('capture', help='copy every conversation changed since its last capture, open ones included '
                                     '(the 15-minute timer; no images, seals or trimming)')
    install = verbs.add_parser('install-capture', help='install and enable the capture, daily sweep and census system timers')
    install.add_argument('--dry-run', action='store_true', help='compare unit files without installing or enabling')
    verbs.add_parser('junk', help='remove the Claude host empty-sid row residue; monitor background progress')
    trim = verbs.add_parser('prune', help='trim verified sealed-program history (the Manager acts on Dan\'s word)')
    trim.add_argument('--dry-run', action='store_true', help='report only; JSON beside the archive')
    trim.add_argument('--key', type=_restore_key, help='trim one recorded conversation with the shared rule')
    trim.add_argument('--now', action='store_true', help='with --key, set aside age only; every other hold remains')
    hprune = verbs.add_parser('host-prune', help='prune closed, History-verified host sessions (Neon typed controls and Claude orphan/sealed/free events) via Host.forget')
    hprune.add_argument('--dry-run', action='store_true', help='report candidates and holds without writing originals or calling Host.forget')
    hprune.add_argument('--wait', action='store_true', help='wait for the host background deleter to finish and stamp pruned_at')
    hprune.add_argument('--limit', type=int, default=None, help='maximum sessions to admit in this run')
    hprune.add_argument('--neon-grace-minutes', type=float, default=30.0, help='minimum minutes past close for Neon workers (usage-ingest buffer)')
    hprune.add_argument('--claude-free-grace-minutes', type=float, default=60.0, help='minimum minutes past close for freestanding Claude workers/helpers')
    copies = verbs.add_parser('facts', help='one-off: the compact copy for sessions archived without one')
    copies.add_argument('--backfill', action='store_true', required=True)
    copies.add_argument('--limit', type=int, help='at most this many sessions in this run')
    seals = verbs.add_parser('seals', help='one-time pre-ledger seal index backfill (Workflowy reads only)')
    seals.add_argument('--backfill', action='store_true', required=True)
    return cli


# @beacon[
#   id=opc-history@main,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=History CLI dispatch: handles capture (invoking history_host_prune.run_after_capture after lock release when trim_enabled; HistoryBusy exits 0), sweep (exits 1 on tripwire_halt or HistoryBusy), host-prune, archive, verify, export, rebuild, status, migrate, backfill-turns, facts, seals, junk and install-capture, and routes prune (--key/--now) and restore through history_trim.,
# ]
def main(argv=None):
    """Dispatch App-independent capture and daily maintenance, with Keep and trim status."""
    import history_trim
    args = parser().parse_args(argv)
    if args.verb == 'install-capture':
        try:
            return history_capture_units.install_capture_units(dry_run=args.dry_run)
        except (OSError, RuntimeError) as error:
            print(f'oc.sh history install-capture: {error}', file=sys.stderr)
            return 1
    settings = oc_history_settings.load()
    if args.verb == 'junk':
        return junk()
    if args.verb == 'host-prune':
        import history_host_prune
        try:
            result = history_host_prune.prune_host(
                settings=settings, dry_run=args.dry_run, automatic=True, wait=args.wait,
                max_sessions=args.limit, neon_grace_minutes=args.neon_grace_minutes,
                claude_free_grace_minutes=args.claude_free_grace_minutes,
            )
            print('history host-prune ' + compact({
                'state': result['state'], 'dry_run': result['dry_run'],
                'eligible': len(result['eligible']), 'admitted': len(result['admitted']),
                'deleted': len(result['deleted']), 'pending': len(result['pending']),
                'skipped': len(result['skipped']), 'failures': len(result['failures']),
                'counts_by_bucket': result['counts_by_bucket'],
                'held_by_reason': result['held_by_reason'],
                'originals_files': len(result['originals']),
                'originals_bytes': sum(o.get('bytes', 0) for o in result['originals']),
                'duration_seconds': round(result['duration_seconds'], 2),
                **({'reason': result['reason']} if result.get('reason') else {}),
                **({'failure_samples': result['failures'][:10]} if result['failures'] else {}),
                **({'skip_samples': result['skipped'][:10]} if result['skipped'] else {}),
            }), flush=True)
            return int(bool(result['failures']))
        except HistoryBusy as busy:
            print(f'history host-prune: {busy}; nothing was pruned', flush=True)
            return 1
        except Exception as error:
            print(f'history host-prune: {error}; the command did not complete', flush=True)
            return 1
    if args.verb == 'prune':
        if args.now and not args.key:
            parser().error('--now requires --key')
        try:
            result = (history_trim.trim_one(args.key, now=args.now, settings=settings, dry_run=args.dry_run)
                      if args.key else history_trim.run(settings=settings, dry_run=args.dry_run))
            return int(bool(result['failures']) or bool(args.key and result['skipped']))
        except HistoryBusy as busy:
            print(f'history prune: {busy}; nothing was trimmed: run the same command again', flush=True)
            return 1
        except Exception as error:
            print(f'history prune: {error}; the command did not complete', flush=True)
            return 1
    if args.verb == 'status':
        report = status(settings)
        report['capture_timer'] = history_capture_units.timer_status()
        print(compact(report))
        return 0
    if args.verb == 'migrate':
        con = open_archive(settings.archive_path)
        try:
            print(compact({'schema_version': SCHEMA_VERSION, 'archive_path': str(settings.archive_path)}))
            return 0
        finally:
            con.close()
    if args.verb == 'backfill-turns':
        con = open_archive(settings.archive_path)
        try:
            result = backfill_turns(con, batch=args.batch, max_seconds=args.max_seconds,
                                    rewrite_bodies=args.rewrite_bodies)
            print(compact(result))
            return int(bool(result['failed']))
        finally:
            con.close()
    if args.verb == 'rebuild':
        print(compact(rebuild(args.from_exports, args.to)))
        return 0
    if args.verb == 'restore':
        con = None
        try:
            seed_missing(settings)
            con = open_archive(settings.archive_path)
            result = history_trim.restore(args.key, con=con, settings=settings)
        except Exception as error:
            item = {'key': args.key, 'backend': args.key.split(':')[0], 'outcome': 'failed', 'original': None,
                    'detail': 'History preparation: ' + str(error) + '; run the same command again',
                    'differences': [], 'not_imported': []}
            result = {'key': args.key, 'conversations': [item], 'history_cleared': [],
                      'exports': {'exported': [], 'failures': []}}
            history_log('restore ' + compact(item), settings)
        finally:
            if con is not None:
                con.close()
        _print_restore(result)
        return int(bool(result['exports']['failures']) or any(
            item['outcome'] not in ('restored', 'already-restored') for item in result['conversations']))
    if args.verb in ('sweep', 'seals', 'export', 'facts', 'capture') or (args.verb == 'archive' and not args.dry_run):
        seed_missing(settings)  # a missing archive starts from its backups, never empty over them
    if args.verb == 'capture':
        try:
            with history_capture_lock(settings):
                con = open_archive(settings.archive_path)
                try:
                    result = capture(con, settings)
                finally:
                    con.close()
        except HistoryBusy as busy:
            print('history capture ' + compact({'state': 'skipped', 'expected': True, 'reason': str(busy),
                                                'next': 'the next 15-minute run takes it'}), flush=True)
            return 0
        if settings.trim_enabled:
            import history_host_prune
            result['host_prune'] = history_host_prune.run_after_capture(settings)
        print('history capture ' + compact(capture_summary(result)), flush=True)
        return int(bool(result['failed']))
    if args.verb == 'sweep' and (halted := tripwire_halt()):
        con = open_archive(settings.archive_path, readonly=True)
        try:
            _write_trim_status(con, settings, error=RuntimeError(halted))
        finally:
            if con:
                con.close()
        print(compact({'skipped': halted, 'next': 'the next scheduled check after `oc.sh tripwire resume`'}), flush=True)
        return 1
    if args.verb in ('sweep', 'seals'):
        con = open_archive(settings.archive_path)
        try:
            if args.verb == 'sweep':
                try:
                    result = sweep(con, settings)
                except HistoryBusy as busy:
                    print(compact({'skipped': str(busy), 'next': 'the next scheduled check runs the sweep'}), flush=True)
                    return 1
                failed = result['failed'] or result['exports']['failures'] or result.get('seals', {}).get('failures') or result.get('trim', {}).get('failures')
            else:
                result = backfill_seals(con, settings=settings)
                result['seal_units_updated'] = refresh_seals(con)
                result['exports'] = export_archive(con, settings)
                failed = result['failures'] or result['exports']['failures']
            print(compact(sweep_summary(result) if args.verb == 'sweep' else result))
            return int(bool(failed))
        finally:
            con.close()
    if args.verb == 'verify':
        con = open_archive(settings.archive_path, readonly=True)
        try:
            result = verify_archive(con, settings, program=(_core(args.program) or args.program) if args.program else None,
                                    keys=args.sessions)
            print(compact(result))
            return int(any(not r['ok'] for r in result['sessions']))
        finally:
            if con:
                con.close()
    if args.verb == 'facts':
        con = open_archive(settings.archive_path)
        try:
            result = backfill_facts(con, settings, limit=args.limit)
            result['exports'] = export_archive(con, settings)
            print(compact(result))
            return int(bool(result.get('failed')) or bool(result['exports']['failures']))
        finally:
            con.close()
    if args.verb == 'export':
        con = open_archive(settings.archive_path)
        try:
            result = export_archive(con, settings, month=args.month)
            print(compact(result))
            return int(bool(result['failures']))
        finally:
            con.close()
    selection = Selection(program=_core(args.program) or args.program if args.program else None,
                          idle=args.idle, all=args.all, sessions=set(args.sessions) if args.sessions else None,
                          dry_run=args.dry_run)
    if not selection.all and not selection.program and not selection.sessions and selection.idle is None:
        selection.idle = settings.sweep_idle_hours
    con = open_archive(settings.archive_path, readonly=True) if selection.dry_run else open_archive(settings.archive_path)
    if con is None:
        con = open_archive(':memory:')
    try:
        sources = Sources()
        result = archive(con, selection, sources=sources, settings=settings)
        if selection.dry_run:
            keys = set(result['written']) | {r['key'] for r in con.execute('SELECT key,program_core FROM sessions')
                    if not selection.program or r['program_core'] == selection.program}
            if selection.sessions:
                keys &= selection.sessions
            result['verification'] = verify_archive(con, settings, sources=sources, keys=sorted(keys))
        else:
            finish_archive_run(con, settings, result, sources=sources, backfill=selection.all)
        print(compact(result))
        return int(bool(result['failed'] or result.get('exports', {}).get('failures') or result.get('seals', {}).get('failures')))
    finally:
        con.close()


if __name__ == '__main__':
    raise SystemExit(main())
