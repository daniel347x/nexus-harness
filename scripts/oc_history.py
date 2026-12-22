#!/usr/bin/env python3
"""Reduced conversation History and its offline images, through ``oc.sh history``.

Room alone supplies managed attribution. Native transcript files and OpenCode
HTTP supply conversation bytes, not ownership or lifecycle. New bodies carry
no inferred authorship; older V4 bodies and turn rows remain archival-legacy
material. Post-C7 Antigravity (Neon) transcripts enumerate via Room's ordered
running_sessions union stopped_sessions union purges_active, capture reduced History via pure agy_records
into archive.sqlite3 and history_captures, and purge purge-only via history_trim.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import uuid
import zlib

sys.dont_write_bytecode = True

import agy_records
import claude_records
import history_capture_units
import manager_session_ids
import oc_client
import oc_history_settings
import session_ids

SCHEMA_VERSION, ARCHIVE_VERSION = 4, 5
NOTICE_LABEL = 1000
ARCHIVE_ROLES = ('manager', 'conductor', 'worker', 'helper', 'seat', 'base',
                 'subagent', 'standing', 'desk', 'proxy', 'utility')
ROLE_ALIASES = {'manager_fork': 'worker', 'manager_sub': 'manager', 'conductor_fork': 'conductor',
                'desk-run': 'desk', 'desk-explain': 'desk', 'desk-grill': 'desk',
                'relay-leg': 'worker', 'relay-auditor': 'worker', 'catch-up': 'worker',
                'seat_fork': 'seat', 'warm': 'base', 'desk_report': 'desk',
                'claim-writer': 'utility', 'engine-daily': 'utility',
                'boom': 'utility', 'finder': 'utility', 'probe': 'utility'}
TURN_AUTHOR_KINDS = tuple(tomllib.loads(
    (Path(__file__).resolve().parents[1] / 'config/actors.toml').read_text(
        encoding='utf-8'))['author_kinds']['values']) + ('assistant',)
SEGMENT_KINDS = ('said', 'relayed', 'pasted', 'unsure', 'reply_prefix',
                 'reply_user', 'assistant')
SESSION_TYPES = (
    ('key', 'TEXT PRIMARY KEY NOT NULL'), ('unit_key', 'TEXT NOT NULL'),
    ('backend', "TEXT NOT NULL CHECK(backend IN ('claude','opencode','antigravity'))"),
    ('id', 'TEXT NOT NULL'), ('native_uuid', 'TEXT NOT NULL'),
    ('program_core', 'TEXT'), ('parent_key', 'TEXT'), ('kind', 'TEXT NOT NULL'),
    ('role', 'TEXT'), ('title', 'TEXT'), ('chosen_name', 'TEXT'),
    ('socket', 'TEXT'), ('manager_session', 'TEXT'), ('cwd', 'TEXT'),
    ('created_at', 'INTEGER'), ('first_at', 'INTEGER'), ('last_at', 'INTEGER'),
    ('close_reason', 'TEXT'), ('outcome', 'TEXT'), ('cost_usd', 'REAL'),
    ('tokens_json', 'TEXT'), ('models_json', 'TEXT NOT NULL'),
    ('levels_json', 'TEXT NOT NULL'), ('turns', 'INTEGER NOT NULL'),
    ('turn_facts_json', 'TEXT NOT NULL'), ('telemetry_json', 'TEXT'),
    ('source_json', 'TEXT NOT NULL'), ('notes_json', 'TEXT'),
    ('raw_bytes', 'INTEGER NOT NULL'), ('witness', 'TEXT NOT NULL'),
    ('body_sha256', 'TEXT NOT NULL'), ('body_bytes', 'INTEGER NOT NULL'),
    ('archived_at', 'INTEGER NOT NULL'), ('pruned_at', 'INTEGER'),
    ('restored_at', 'INTEGER'), ('archive_version', 'INTEGER NOT NULL'),
    ('is_subagent', 'INTEGER NOT NULL DEFAULT 0'), ('agent_id', 'TEXT'),
    ('manager_ordinal', 'INTEGER'), ('manager_sub_ordinal', 'TEXT'),
)
SESSION_COLUMNS = tuple(name for name, _ in SESSION_TYPES)
UNIT_COLUMNS = ('unit_key', 'kind', 'program_core', 'first_at', 'last_at',
                'sessions', 'cost_usd', 'backends_json', 'sealed_at', 'seal',
                'telemetry_json', 'archived_at')
TURN_COLUMNS = ('key', 'seq', 'turn_id', 'role', 'ts', 'origin',
                'author_kind', 'segments_json')
FACTS_COLUMNS = ('key', 'version', 'codec', 'body', 'sha256')
_SESSION_DDL = ','.join(name + ' ' + kind for name, kind in SESSION_TYPES)
_UNIT_DDL = """unit_key TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL,
    program_core TEXT, first_at INTEGER, last_at INTEGER, sessions INTEGER NOT NULL,
    cost_usd REAL, backends_json TEXT NOT NULL, sealed_at INTEGER, seal TEXT,
    telemetry_json TEXT, archived_at INTEGER NOT NULL"""
_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS sessions_unit_last ON sessions(unit_key,last_at);
CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_core);
CREATE INDEX IF NOT EXISTS sessions_last ON sessions(last_at);
CREATE INDEX IF NOT EXISTS sessions_id ON sessions(id);
CREATE INDEX IF NOT EXISTS sessions_manager_ord ON sessions(manager_ordinal,manager_sub_ordinal);
CREATE INDEX IF NOT EXISTS units_last ON units(last_at DESC,unit_key DESC);
"""
DDL = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions ({_SESSION_DDL}, UNIQUE(backend,id));
CREATE TABLE IF NOT EXISTS bodies (key TEXT PRIMARY KEY REFERENCES sessions(key),
    codec TEXT NOT NULL CHECK(codec='zlib-json'), body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS units ({_UNIT_DDL});
CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, version INTEGER NOT NULL,
    codec TEXT NOT NULL CHECK(codec='zlib-json'), body BLOB NOT NULL, sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS session_turns (
    key TEXT NOT NULL REFERENCES sessions(key), seq INTEGER NOT NULL, turn_id TEXT,
    role TEXT NOT NULL, ts INTEGER, origin TEXT, author_kind TEXT NOT NULL,
    segments_json TEXT NOT NULL, PRIMARY KEY(key,seq));
""" + _INDEX_DDL


def compact(value, *, sort_keys=False):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=sort_keys)


def now_ms():
    return int(time.time() * 1000)


def stamp_ms(value):
    """Decode a native Claude timestamp; absence remains absent."""
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000)
        except (ValueError, OverflowError):
            return None
    if type(value) in (int, float):
        return int(value * 1000)
    return None


def _positive_ms(value):
    return value if type(value) is int and value > 0 else None


def _present_min(values):
    known = [value for value in values if value is not None]
    return min(known) if known else None


def _present_max(values):
    known = [value for value in values if value is not None]
    return max(known) if known else None


# @beacon[
#   id=opc-history@normalize_role,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=Normalize only an explicitly recorded role; missing roles stay None even for native subagents. Unknown historical spellings remain in a legacy note rather than becoming a managed role.,
# ]
def normalize_role(raw, *, kind=None, migration=False):
    if raw is None or str(raw).strip() == '':
        return None, None
    value = str(raw).strip().lower()
    if value in ARCHIVE_ROLES:
        return value, None
    if value in ROLE_ALIASES:
        return ROLE_ALIASES[value], None
    if migration:
        return None, str(raw)
    raise ValueError(f'unknown archive role: {raw!r}')


def _prepare_session_row(row, *, migration=False):
    """Normalize archive syntax, never discover managed attribution."""
    result = dict(row)
    role, legacy = normalize_role(result.get('role'), migration=migration)
    result['role'] = role
    ident = result['id']
    if isinstance(ident, str) and ident.startswith('foreign:antigravity:'):
        cid = ident[len('foreign:antigravity:'):]
        if str(uuid.UUID(cid)) != cid:
            raise ValueError(f'not a canonical foreign antigravity conversation id: {ident!r}')
        result['native_uuid'] = result.get('native_uuid') or cid
        result['is_subagent'] = 0
        result['agent_id'] = None
    else:
        ref = session_ids.parse_session_id(ident)
        result['native_uuid'] = result.get('native_uuid') or ref.native_id
        subagent = result.get('is_subagent') == 1 or result['kind'] == 'subagent'
        result['is_subagent'] = int(subagent)
        result['agent_id'] = (result.get('agent_id') or ref.agent_id) if subagent else None
    if migration and result.get('manager_session'):
        try:
            manager = manager_session_ids.parse_manager_session(
                result['manager_session'], allow_bare=True)
        except ValueError:
            manager = None
        if manager is not None:
            result['manager_ordinal'] = manager.ordinal
            result['manager_sub_ordinal'] = manager.sub_ordinal or None
    if legacy is not None:
        notes = json.loads(result.get('notes_json') or '{}')
        notes['legacy_role'] = legacy
        result['notes_json'] = compact(notes)
    return result


class ArchiveMigrationRequired(RuntimeError):
    """The explicit writer migration must run before this read."""


def meta_get(con, key):
    if con is None:
        return None
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return row[0] if row is not None else None


def meta_set(con, key, value):
    con.execute('INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (key, str(value)))


def _upsert(con, table, columns, row):
    key, *others = columns
    con.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES "
                f"({','.join('?' for _ in columns)}) ON CONFLICT({key}) DO UPDATE SET "
                + ','.join(f'{name}=excluded.{name}' for name in others),
                tuple(row.get(name) for name in columns))


def _migrate_archive(con, version):
    """Use the archive's declared version to make its clocks nullable, preserving bodies."""
    if version >= SCHEMA_VERSION:
        return
    con.execute('PRAGMA foreign_keys=OFF')
    con.execute('BEGIN IMMEDIATE')
    try:
        sessions = [_prepare_session_row(dict(row), migration=True)
                    for row in con.execute('SELECT * FROM sessions')]
        units = [dict(row) for row in con.execute('SELECT * FROM units')]
        con.execute(f'CREATE TABLE sessions_next ({_SESSION_DDL}, UNIQUE(backend,id))')
        con.execute(f'CREATE TABLE units_next ({_UNIT_DDL})')
        for row in sessions:
            _upsert(con, 'sessions_next', SESSION_COLUMNS, row)
        for row in units:
            _upsert(con, 'units_next', UNIT_COLUMNS, row)
        con.execute('DROP TABLE sessions')
        con.execute('DROP TABLE units')
        con.execute('ALTER TABLE sessions_next RENAME TO sessions')
        con.execute('ALTER TABLE units_next RENAME TO units')
        con.execute('DROP TABLE IF EXISTS neon_inventory')
        meta_set(con, 'schema_version', SCHEMA_VERSION)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.execute('PRAGMA foreign_keys=ON')


# @beacon[
#   id=opc-history@open_archive,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=Open History using its declared schema version without column or table probes or a SQLite wait cap; migrate nullable clocks transactionally and preserve legacy bodies and turn rows offline.,
# ]
def open_archive(path, *, readonly=False):
    memory = str(path) == ':memory:'
    target = Path(path) if not memory else None
    if readonly:
        if target is None or not target.exists():
            return None
        con = sqlite3.connect(target.resolve().as_uri() + '?mode=ro',
                              uri=True, isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            if int(meta_get(con, 'schema_version')) < SCHEMA_VERSION:
                raise ArchiveMigrationRequired(f'{path}: run oc.sh history migrate')
        except BaseException:
            con.close()
            raise
        return con
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    con = sqlite3.connect(':memory:' if memory else str(target), isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=FULL')
        con.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        version = meta_get(con, 'schema_version')
        if version is not None:
            _migrate_archive(con, int(version))
        con.executescript('BEGIN IMMEDIATE;\n' + DDL)
        meta_set(con, 'schema_version', SCHEMA_VERSION)
        meta_set(con, 'archive_version', ARCHIVE_VERSION)
        con.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('created_at', str(now_ms())))
        con.commit()
        con.execute('PRAGMA foreign_keys=ON')
        if target is not None:
            os.chmod(target, 0o600)
        return con
    except BaseException:
        con.rollback()
        con.close()
        raise


class IncompleteTranscript(ValueError):
    """A partially written trailing record is retried by the next scheduled capture."""


def transcript_records(path):
    with Path(path).open('rb') as source:
        for line in source:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (ValueError, UnicodeError, RecursionError):
                if not line.endswith(b'\n'):
                    raise IncompleteTranscript('incomplete-last-line') from None
                record = None
            yield line, record if isinstance(record, dict) else None


# @beacon[
#   id=opc-history@claude_transcript_witness,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Witness the whole native Claude transcript using its OS file identity and last record UUID; filesystem metadata is never used as a conversation clock.,
# ]
def claude_transcript_witness(path, *, snapshot=None):
    if snapshot is None:
        stat, last_uuid = Path(path).stat(), None
        for _, record in transcript_records(path):
            if record is not None and isinstance(record.get('uuid'), str):
                last_uuid = record['uuid']
    else:
        stat, last_uuid = snapshot
    return compact({'kind': 'claude-transcript', 'ino': stat.st_ino, 'size': stat.st_size,
                    'mtime_ns': stat.st_mtime_ns, 'last_uuid': last_uuid}, sort_keys=True)


# @beacon[
#   id=opc-history@opencode_witness,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Witness native OpenCode info read before its full messages using message count and its recorded updated and idle clocks only.,
# ]
def opencode_witness(info, messages):
    times = info.get('time') or {}
    return compact({'kind': 'opencode-session', 'messages': len(messages),
                    'time_updated': times.get('updated'), 'time_idle': times.get('idle')},
                   sort_keys=True)


@dataclass
class Reduced:
    turns: list = field(default_factory=list)
    created_at: int | None = None
    last_at: int | None = None
    cost: float | None = None
    tokens: dict | None = None
    cwd: str | None = None
    facts: dict = field(default_factory=dict)
    notes: dict = field(default_factory=lambda: {
        'unparsable_lines': 0, 'unknown_record_types': {}})
    witness: str = ''
    raw_bytes: int = 0
    fork: bool = False
    compact: dict | None = None


def native_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def turn(role, ts, text, ident=None):
    item = {'seq': 0, 'role': role, 'ts': ts, 'text': text}
    if native_id(ident):
        item['id'] = ident
    return item


def add_turn(reduced, item):
    item['seq'] = len(reduced.turns)
    reduced.turns.append(item)


def tool_entry(name, status, value, child=None, ident=None):
    item = {'name': name, 'status': status, 'preview': compact(value)[:120], 'child': child}
    if native_id(ident):
        item['id'] = ident
    return item


def _reduced_facts(reduced):
    """Display-only native facts, never a speaker or lifecycle judgment."""
    reduced.facts = {
        'status': 'complete',
        'models': list(dict.fromkeys(t['model'] for t in reduced.turns if 'model' in t)),
        'levels': list(dict.fromkeys(t['effort'] for t in reduced.turns if 'effort' in t)),
        'records': len(reduced.turns),
        'unreadable': reduced.notes['unparsable_lines'],
    }
    return reduced


# @beacon[
#   id=opc-history@reduce_claude,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Reduce native Claude prompts and split answers in file order with tool input previews; queued deliveries use claude_records.queued_delivery unchanged, clocks are transcript timestamps, and no prose speaker classifier or managed metadata reader runs.,
# ]
def reduce_claude(path, *, subagent=False, children=None, native_uuid=None, fork_at=None):
    reduced, pending, pending_id = Reduced(), [], None
    stat, last_uuid, results, calls = Path(path).stat(), None, {}, {}
    children = {} if children is None else children

    def flush():
        nonlocal pending, pending_id
        if not pending:
            return
        ordered = sorted(pending, key=lambda r: r['apiBlockIndex']) if all(
            type(r.get('apiBlockIndex')) is int for r in pending) else pending
        texts, tools = [], []
        for record in ordered:
            content = record['message'].get('content')
            content = [{'type': 'text', 'text': content}] if isinstance(content, str) else content
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'text' and isinstance(block.get('text'), str):
                    texts.append(block['text'])
                elif block.get('type') == 'tool_use':
                    ident = block.get('id')
                    entry = tool_entry(str(block.get('name') or '?'), results.get(ident, 'unknown'),
                                       block.get('input'), children.get(ident), ident)
                    tools.append(entry)
                    calls.setdefault(ident, []).append(entry)
        if any(texts) or tools:
            item = turn('assistant', stamp_ms(ordered[0].get('timestamp')), '\n'.join(texts), pending_id)
            if tools:
                item['tools'] = tools
            model = ordered[0]['message'].get('model')
            effort = next((r['effort'] for r in ordered if isinstance(r.get('effort'), str)), None)
            if isinstance(model, str):
                item['model'] = model
            if effort is not None:
                item['effort'] = effort
            add_turn(reduced, item)
        pending, pending_id = [], None

    drops = {'attachment', 'queue-operation', 'last-prompt', 'atis-latch', 'cost-state', 'mode', 'system'}
    for _, record in transcript_records(path):
        if record is None:
            flush()
            reduced.notes['unparsable_lines'] += 1
            continue
        if isinstance(record.get('uuid'), str):
            last_uuid = record['uuid']
        stamp = stamp_ms(record.get('timestamp'))
        reduced.created_at = _present_min((reduced.created_at, stamp))
        reduced.last_at = _present_max((reduced.last_at, stamp))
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
            content = message.get('content')
            content = [{'type': 'text', 'text': content}] if isinstance(content, str) else content
            text = []
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_result':
                    tool_id = block.get('tool_use_id')
                    status = 'error' if block.get('is_error') is True else 'ok'
                    results[tool_id] = 'error' if results.get(tool_id) == 'error' else status
                    for entry in calls.get(tool_id, ()):
                        entry['status'] = results[tool_id]
                elif block.get('type') == 'text' and isinstance(block.get('text'), str):
                    text.append(block['text'])
            if any(text):
                add_turn(reduced, turn('user', stamp, '\n'.join(text), record.get('uuid')))
        elif (queued := claude_records.queued_delivery(record)) is not None:
            source = queued['source_uuid']
            ident = source if source and all(t.get('id') != source for t in reduced.turns) else record.get('uuid')
            item = turn('user', stamp, queued['text'], ident)
            if queued['origin'] is not None:
                item['origin'] = queued['origin']
            add_turn(reduced, item)
        elif kind == 'cost-state':
            cost = record.get('totalCostUSD')
            reduced.cost = cost if type(cost) in (int, float) else None
            reduced.tokens = record.get('modelUsage')
        elif kind not in drops and not (isinstance(kind, str) and kind.startswith('api-request')):
            label = str(kind)
            reduced.notes['unknown_record_types'][label] = (
                reduced.notes['unknown_record_types'].get(label, 0) + 1)
    flush()
    reduced.raw_bytes = stat.st_size
    reduced.witness = claude_transcript_witness(path, snapshot=(stat, last_uuid))
    return _reduced_facts(reduced)


def notice_label(text):
    if not isinstance(text, str):
        return ''
    end = text.find('>\n') if text.startswith('<') else -1
    label = text[:end + 1] if end >= 0 else text.split('\n', 1)[0]
    return label if len(label) <= NOTICE_LABEL else label[:NOTICE_LABEL - 1] + '…'


# @beacon[
#   id=opc-history@reduce_opencode,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Reduce OpenCode HTTP messages with native ids and input previews; incomplete native usage stays None rather than becoming a partial total, and only positive recorded info clocks label the conversation.,
# ]
def reduce_opencode(info, messages):
    times = info.get('time') or {}
    reduced = Reduced(created_at=_positive_ms(times.get('created')),
                      last_at=_present_max(_positive_ms(times.get(k)) for k in ('updated', 'idle')))
    costs, token_rows = [], []
    for message in messages:
        reduced.raw_bytes += len(compact(message).encode('utf-8', errors='backslashreplace'))
        if not isinstance(message, dict):
            reduced.notes['unparsable_lines'] += 1
            continue
        kind, stamp = oc_client.msg_type(message), _positive_ms(oc_client.msg_created(message))
        if kind in ('user', 'shell', 'synthetic'):
            text = message.get('command') if kind == 'shell' else (
                notice_label(message.get('text')) if kind == 'synthetic' else oc_client.msg_text(message))
            if isinstance(text, str) and text:
                item = turn('user', stamp, text, message.get('id'))
                if kind != 'user':
                    item['origin'] = kind
                add_turn(reduced, item)
        elif kind == 'assistant':
            text, tools, native_tools = oc_client.msg_text(message), [], oc_client.msg_tools(message)
            counts = Counter(tool['id'] for tool in native_tools if isinstance(tool['id'], str))
            for tool in native_tools:
                child = tool['metadata'].get('sessionID') if tool['name'] == 'subagent' else None
                tools.append(tool_entry(
                    tool['name'], {'completed': 'ok', 'error': 'error'}.get(tool['status'], 'unknown'),
                    tool['input'], 'opencode:' + child if isinstance(child, str) else None,
                    tool['id'] if counts[tool['id']] == 1 else None))
            if text or tools:
                item = turn('assistant', stamp, text, message.get('id'))
                if tools:
                    item['tools'] = tools
                model = message.get('model') if isinstance(message.get('model'), dict) else {}
                if isinstance(model.get('id'), str):
                    item['model'] = model['id']
                if isinstance(model.get('variant'), str):
                    item['effort'] = model['variant']
                add_turn(reduced, item)
            if type(message.get('cost')) in (int, float):
                costs.append(message['cost'])
            if isinstance(message.get('tokens'), dict):
                token_rows.append(oc_client.msg_tokens(message))
        elif kind == 'idle' and reduced.turns:
            outcome = message.get('outcome')
            reduced.turns[-1]['end'] = outcome if isinstance(outcome, str) and outcome else 'unknown'
    assistants = [message for message in messages
                  if isinstance(message, dict) and oc_client.msg_type(message) == 'assistant']
    reduced.cost = sum(costs) if assistants and all(
        type(message.get('cost')) in (int, float) for message in assistants) else None
    tokens_known = bool(assistants) and all(
        isinstance(message.get('tokens'), dict)
        and all(type(message['tokens'].get(key)) in (int, float) for key in ('input', 'output', 'reasoning'))
        and isinstance(message['tokens'].get('cache'), dict)
        and all(type(message['tokens']['cache'].get(key)) in (int, float) for key in ('read', 'write'))
        for message in assistants)
    if tokens_known:
        reduced.tokens = {key: sum(row[key] for row in token_rows) for key in ('input', 'output', 'reasoning')}
        reduced.tokens['cache'] = {key: sum(row['cache'][key] for row in token_rows) for key in ('read', 'write')}
    reduced.witness = opencode_witness(info, messages)
    return _reduced_facts(reduced)


# @beacon[
#   id=opc-history@reduce_antigravity,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Reduce one Neon transcript from Room transcript_path (or caller-named path) through the pure agy_records decoder: requires decoded committed_end and incomplete_tail (raising IncompleteTranscript on held parallel EOF when allow_incomplete=True), orders witness records strictly by physical byte offset, and sets raw_bytes unconditionally to committed_end without host reads or raw-byte archives.,
# ]
def reduce_antigravity(transcript_path, *, engine_session_id, host_session_id, allow_incomplete=False):
    decoded = agy_records.read_conversation(
        transcript_path, engine_session_id=engine_session_id,
        host_session_id=host_session_id, retained=None, include_tool_bodies=False,
        allow_incomplete_tail=allow_incomplete)
    if decoded['incomplete_tail']:
        raise IncompleteTranscript('incomplete-parallel-batch')
    reduced = Reduced()
    witnesses = []
    for row in decoded['rows']:
        witnesses.append([row['offset'], row['end'], row['recordSha256']])
        stamp = row['created_at_ms']
        reduced.created_at = _present_min((reduced.created_at, stamp))
        reduced.last_at = _present_max((reduced.last_at, stamp))
        if row['kind'] not in ('user', 'assistant') or row['isMeta']:
            continue
        text = row['text']
        if text:
            item = turn(row['kind'], stamp, text, row['uuid'])
            if row['kind'] == 'assistant' and isinstance(row.get('model'), str):
                item['model'] = row['model']
            add_turn(reduced, item)
    witnesses.sort(key=lambda item: item[0])
    reduced.raw_bytes = decoded['committed_end']
    reduced.witness = compact({'kind': 'antigravity-transcript', 'records': witnesses}, sort_keys=True)
    return _reduced_facts(reduced)


class NeonCaptureError(RuntimeError):
    """Typed failure during Neon reduced-History capture (never writes history_captures)."""

    def __init__(self, code, message):
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')


class ArchiveWriteRefused(RuntimeError):
    """Typed refusal when an archive.sqlite3 session write is rejected without DB failure."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')


def _canonical_purge_refusal(reading, session_id):
    """Check canonical engine.sqlite3:purges via Room.purge outside archive.sqlite3 write transactions."""
    ans = reading.purge(session_id)
    if isinstance(ans, dict) and ans.get('ok') is True and isinstance(ans.get('data'), dict):
        state = ans['data'].get('state')
        if state in ('purged', 'deleting'):
            return state, f'canonical purge state is {state}'
        if state in ('pending', 'planned', 'withdrawn', 'plan_returned', 'restored'):
            return None
        raise RuntimeError(f'unexpected canonical purge state for {session_id}: {state!r}')
    if (
        isinstance(ans, dict)
        and ans.get('ok') is False
        and isinstance(ans.get('error'), dict)
        and ans['error'].get('code') == 'not_found'
    ):
        return None
    raise RuntimeError(f'Room.purge({session_id}) unreadable: {compact(ans)}')


def _utc_iso(now=None):
    if now is None:
        return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    if isinstance(now, str):
        return now
    return datetime.fromtimestamp(float(now), tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _read_and_hash_neon_source(path, *, allow_incomplete=False):
    """Read and hash a regular non-symlink Neon transcript with before/after fstat stability check."""
    target = Path(path)
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError) as error:
        raise NeonCaptureError('capture_source_missing', f'{target}: {error}') from None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise NeonCaptureError('capture_source_missing', f'{target}: symlink refused') from None
        raise NeonCaptureError('capture_source_missing', f'{target}: {error}') from None
    try:
        st1 = os.fstat(fd)
        if not stat.S_ISREG(st1.st_mode):
            raise NeonCaptureError('capture_source_missing', f'{target}: not a regular file')
        chunks = []
        while True:
            block = os.read(fd, 65536)
            if not block:
                break
            chunks.append(block)
        raw = b''.join(chunks)
        st2 = os.fstat(fd)
    except NeonCaptureError:
        raise
    except OSError as error:
        raise NeonCaptureError('capture_decode_failed', f'{target}: read error: {error}') from None
    finally:
        os.close(fd)
    try:
        st_path = os.lstat(target)
    except OSError as error:
        raise NeonCaptureError('capture_source_missing', f'{target}: {error}') from None
    if (
        (st1.st_dev, st1.st_ino, st1.st_size, st1.st_mtime_ns)
        != (st2.st_dev, st2.st_ino, st2.st_size, st2.st_mtime_ns)
        or (st_path.st_dev, st_path.st_ino) != (st1.st_dev, st1.st_ino)
        or len(raw) != st1.st_size
    ):
        if allow_incomplete:
            raise IncompleteTranscript('torn-append')
        raise NeonCaptureError('capture_decode_failed', f'{target}: file changed during read (torn append)')
    if raw and not raw.endswith(b'\n'):
        if allow_incomplete:
            raise IncompleteTranscript('incomplete-last-line')
        raise NeonCaptureError('capture_decode_failed', f'{target}: incomplete trailing JSONL line')
    return raw, len(raw), hashlib.sha256(raw).hexdigest(), st1


def _upsert_history_capture(
    engine_store,
    *,
    session_id,
    engine,
    engine_session_id,
    source_path,
    source_sha256,
    source_size,
    archive_key,
    body_sha256,
    recorded_at,
    recorded_by,
):
    with engine_store.write('purge') as tx:
        tx.execute(
            'INSERT INTO history_captures ('
            'session_id, engine, engine_session_id, status, '
            'source_path, source_sha256, source_size, '
            'archive_key, body_sha256, recorded_at, recorded_by'
            ") VALUES (?, ?, ?, 'captured', ?, ?, ?, ?, ?, ?, ?) "
            'ON CONFLICT(session_id) DO UPDATE SET '
            'engine=excluded.engine, '
            'engine_session_id=excluded.engine_session_id, '
            'status=excluded.status, '
            'source_path=excluded.source_path, '
            'source_sha256=excluded.source_sha256, '
            'source_size=excluded.source_size, '
            'archive_key=excluded.archive_key, '
            'body_sha256=excluded.body_sha256, '
            'recorded_at=excluded.recorded_at, '
            'recorded_by=excluded.recorded_by',
            (
                session_id,
                engine,
                engine_session_id,
                source_path,
                source_sha256,
                source_size,
                archive_key,
                body_sha256,
                recorded_at,
                recorded_by,
            ),
        )


# @beacon[
#   id=opc-history@_neon_inventory_from_room,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Neon capture inventory unions engine-selected running and stopped sessions with engine-selected rowed active purge targets, then exact Room.session reads. Exclude only the canonical foreign namespace before purge projection; keep all stopped resumable members and visible read/cursor errors.,
# ]
def _neon_inventory_from_room(reading):
    """Neon capture inventory from engine-selected sessions and rowed active purges, deduplicated by id."""
    open_ans = reading.running_sessions(engine='antigravity', live=False)
    if not isinstance(open_ans, dict) or open_ans.get('ok') is not True or not isinstance(open_ans.get('items'), list):
        raise RuntimeError('Room.running_sessions(engine=antigravity) refused: ' + compact(open_ans))
    by_id = {}
    for row in open_ans['items']:
        by_id[row['id']] = row
    cursor = None
    while True:
        page = reading.stopped_sessions(engine='antigravity', limit=200, cursor=cursor, live=False)
        if not isinstance(page, dict) or page.get('ok') is not True or not isinstance(page.get('items'), list):
            raise RuntimeError('Room.stopped_sessions(engine=antigravity) refused: ' + compact(page))
        for row in page['items']:
            by_id.setdefault(row['id'], row)
        if not page['has_more']:
            break
        next_cursor = page['next_cursor']
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise RuntimeError('Room.stopped_sessions returned has_more without an advancing next_cursor')
        cursor = next_cursor
    cursor = None
    while True:
        page = reading.purges_active(engine='antigravity', rowed_only=True, limit=200, cursor=cursor)
        if not isinstance(page, dict) or page.get('ok') is not True or not isinstance(page.get('items'), list):
            raise RuntimeError('Room.purges_active refused: ' + compact(page))
        for item in page['items']:
            target = item.get('target')
            if target in by_id:
                continue
            by_id[target] = _room_data(reading.session(target, live=False))
        if not page['has_more']:
            break
        next_cursor = page['next_cursor']
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor == cursor:
            raise RuntimeError('Room.purges_active returned has_more without an advancing next_cursor')
        cursor = next_cursor
    return [(sid, by_id[sid]) for sid in sorted(by_id)]


def _writable_store(candidate):
    """Return True strictly when candidate is a writable Store (never read_only=True)."""
    return (
        candidate is not None
        and hasattr(candidate, 'write')
        and not getattr(candidate, 'read_only', False)
    )


# @beacon[
#   id=opc-history@attest_history_caller,
#   slice_labels=opc-history,opc-trim,opc-data-map,
#   kind=ast,
#   comment=Attest History CLI/write callers before any store write or deletion: copies oc_dev_artifacts.py:158-231 using aligned I-3 session check_caller when a session env var or explicit caller is given, else Linux cgroup-v2 I-13 attested_unit verifying the exact job:<expected_unit> and required_act in config/field_ownership.toml; refuses unattested callers and wrong units loudly with zero default actor.,
# ]
def attest_history_caller(
    expected_unit,
    required_act,
    *,
    store=None,
    room=None,
    env=None,
    caller=None,
):
    """Attest either an aligned I-3 session caller (check_caller) or I-13 job:<expected_unit>."""
    from engine.identity import (
        IdentityRefused,
        SESSION_ENV_VARS,
        attested_unit,
        load_non_session_actors,
        session_identity,
    )
    from engine.state import sessions as state_sessions

    active_env = os.environ if env is None else env
    has_session_env = any(
        isinstance(active_env.get(name), str) and bool(str(active_env.get(name)).strip())
        for name in SESSION_ENV_VARS
    )
    if caller is not None or has_session_env:
        sid = caller if caller is not None else session_identity(active_env)
        with ExitStack() as stack:
            snap_store = store
            if snap_store is None and room is not None:
                candidate = getattr(room, 'store', None)
                if candidate is not None and hasattr(candidate, 'read_snapshot'):
                    snap_store = candidate
            if snap_store is None:
                from engine.store import Store
                snap_store = Store.reader()
                stack.callback(snap_store.close)
            with snap_store.read_snapshot() as snap:
                class _SnapTx:
                    def execute(self, sql, args=()):
                        snap_rows = snap.read(sql, args)

                        class _Cur:
                            def fetchone(self):
                                return snap_rows[0] if snap_rows else None

                            def fetchall(self):
                                return list(snap_rows)

                        return _Cur()

                row = state_sessions.check_caller(_SnapTx(), sid, env=active_env)
                return row['id']

    kind, bare_unit = attested_unit(environ=active_env)
    actors = load_non_session_actors()
    actor = f'{kind}:{bare_unit}'
    expected_actor = f'job:{expected_unit}'
    row = actors.get(f'{bare_unit}.service') or {}
    if actor != expected_actor or required_act not in (row.get('acts') or ()):
        raise IdentityRefused(
            'not_attested',
            f'history requires an attested session or {expected_actor} ({required_act}), got {actor!r}',
        )
    return actor


# @beacon[
#   id=opc-history@capture_neon,
#   slice_labels=opc-history,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Sole Neon capture writer and shared read-only capture assessment: canonical Room.purge gate and strict source/hash/decoder checks precede publication; an action list returns required capture work without locks or writes. Live capture retains history_lock then per-key publication locks; final purge retains caller-held history_lock and OFD locks, checksum readback and separate history_captures publication.,
# ]
def capture_neon(
    session_id,
    *,
    source_path,
    engine_session_id=None,
    con=None,
    settings=None,
    room=None,
    store=None,
    caller=None,
    env=None,
    under_purge_lock=False,
    _session_locked=False,
    _acquire_lock=True,
    session_row=None,
    chosen_name=None,
    now=None,
    allow_incomplete=False,
    required_actions=None,
):
    """Read and validate one Neon capture; an action list stops before publication or attestation."""
    dry_run = required_actions is not None
    if not isinstance(session_id, str) or not session_id.strip():
        raise NeonCaptureError('capture_decode_failed', 'session_id must be a non-empty string')
    if source_path is None or not str(source_path).strip():
        raise NeonCaptureError('capture_source_missing', f'{session_id}: source_path is missing')
    settings = oc_history_settings.load() if settings is None else settings
    source_str = str(source_path)

    with ExitStack() as stack:
        if not dry_run and not under_purge_lock and _acquire_lock:
            stack.enter_context(history_lock(settings, 'capture', blocking=False))

        is_foreign = session_id.startswith('foreign:antigravity:')
        key = 'antigravity:' + session_id
        managed = session_row
        reading = room
        owned_room = None
        if not is_foreign:
            if reading is None and store is not None:
                from engine.room import Room
                reading = Room.over(store)
            if reading is None:
                from engine.room import Room
                owned_room = Room.open()
                stack.callback(owned_room.store.close)
                reading = owned_room
            try:
                refusal = _canonical_purge_refusal(reading, session_id)
            except Exception as error:
                raise NeonCaptureError('archive_write_failed', f'{key}: {error}') from None
            if refusal is not None:
                _, msg = refusal
                raise NeonCaptureError('archive_write_refused', f'{key}: {msg}') from None

        owned_con = con is None
        if owned_con:
            if not dry_run:
                seed_missing(settings)
            con = open_archive(settings.archive_path, readonly=dry_run)
            if con is not None:
                stack.callback(con.close)

        _, source_size, source_sha256, st_before = _read_and_hash_neon_source(
            source_str, allow_incomplete=allow_incomplete)

        if is_foreign:
            cid = session_id[len('foreign:antigravity:'):]
            try:
                if str(uuid.UUID(cid)) != cid:
                    raise ValueError('not canonical UUID')
            except ValueError as error:
                raise NeonCaptureError('capture_decode_failed', f'{session_id}: {error}') from None
            decode_host_id = cid
            decode_native_id = cid
            recorded_esid = cid
        else:
            decode_host_id = session_id
            recorded_esid = engine_session_id
            if engine_session_id is not None:
                decode_native_id = engine_session_id
            else:
                try:
                    decode_native_id = session_ids.parse_agy_id(session_id)
                except ValueError as error:
                    raise NeonCaptureError('capture_decode_failed', f'{session_id}: {error}') from None

        try:
            reduced = reduce_antigravity(
                source_str,
                engine_session_id=decode_native_id,
                host_session_id=decode_host_id,
                allow_incomplete=allow_incomplete,
            )
        except IncompleteTranscript:
            raise
        except agy_records.CopyUnavailableError as error:
            raise NeonCaptureError('capture_source_missing', str(error)) from None
        except (agy_records.AgyRecordError, ValueError, OSError) as error:
            raise NeonCaptureError('capture_decode_failed', str(error)) from None

        try:
            st_after = os.lstat(source_str)
        except OSError as error:
            raise NeonCaptureError('capture_source_missing', f'{source_str}: {error}') from None
        if (st_before.st_dev, st_before.st_ino, st_before.st_size, st_before.st_mtime_ns) != (
            st_after.st_dev, st_after.st_ino, st_after.st_size, st_after.st_mtime_ns
        ):
            if allow_incomplete:
                raise IncompleteTranscript('torn-append')
            raise NeonCaptureError('capture_decode_failed', f'{source_str}: file changed during decode (torn append)')

        if not is_foreign and managed is None:
            managed = _room_data(reading.session(session_id, live=False), missing=True)
            if managed is not None and recorded_esid is None:
                recorded_esid = managed.get('engine_session_id')

        if dry_run:
            if con is not None:
                old = con.execute('SELECT witness FROM sessions WHERE key=?', (key,)).fetchone()
                if old is not None and _older_capture(reduced.witness, old['witness']):
                    refusal = ArchiveWriteRefused(
                        'older_capture', f'{key}: incoming capture is older than archived witness')
                    raise NeonCaptureError('archive_write_refused', f'{key}: {refusal}')
            required_actions.append({'action': 'capture_neon', 'target': session_id, 'source_path': source_str})
            return {
                'session_id': session_id, 'engine': 'antigravity',
                'engine_session_id': recorded_esid, 'status': 'capture_required',
                'source_path': source_str, 'source_size': source_size, 'source_sha256': source_sha256,
            }

        engine_store = store if _writable_store(store) else None
        if engine_store is None and reading is not None:
            candidate = getattr(reading, 'store', None)
            if _writable_store(candidate):
                engine_store = candidate
        if engine_store is None and (room is None or getattr(reading, 'store', None) is not None):
            from engine.store import Store
            source_store = store if store is not None else getattr(reading, 'store', None)
            store_path = getattr(source_store, 'path', None)
            owned_store = Store.open(store_path) if store_path is not None else Store.open()
            stack.callback(owned_store.close)
            engine_store = owned_store

        effective_caller = caller
        if effective_caller is None and engine_store is not None:
            effective_caller = attest_history_caller(
                'oc-history-capture',
                'history_capture',
                store=engine_store,
                room=reading,
                env=env,
            )

        core = _program_core(managed['program']) if managed is not None else None
        parent = managed.get('parent') if managed is not None else None
        archive_row = _archive_row(
            key, 'antigravity', session_id, core, reduced,
            parent_key='antigravity:' + parent if parent is not None else None,
            role=managed.get('role') if managed is not None else None,
            socket=managed.get('socket') if managed is not None else None,
            chosen_name=chosen_name,
            source_json=compact({'kind': 'antigravity_transcript'}),
        )
        expected_body_sha256 = hashlib.sha256(compact(reduced.turns).encode('utf-8')).hexdigest()

        try:
            written = write_session(
                con, archive_row, reduced, settings=settings, _session_locked=_session_locked)
        except ArchiveWriteRefused as error:
            raise NeonCaptureError('archive_write_refused', f'{key}: {error}') from None
        except (HistoryBusy, sqlite3.Error, OSError, ValueError) as error:
            raise NeonCaptureError('archive_write_failed', f'{key}: {error}') from None

        try:
            stored_row, _ = stored_turns(con, key)
        except (BodyUnreadable, sqlite3.Error) as error:
            raise NeonCaptureError('archive_write_failed', f'{key}: archive readback failed: {error}') from None
        if stored_row['body_sha256'] != expected_body_sha256:
            raise NeonCaptureError(
                'archive_write_failed',
                f"{key}: archive readback body_sha256 mismatch ({stored_row['body_sha256']} != {expected_body_sha256})",
            )

        recorded_at = _utc_iso(now)
        if engine_store is not None:
            try:
                _upsert_history_capture(
                    engine_store,
                    session_id=session_id,
                    engine='antigravity',
                    engine_session_id=recorded_esid,
                    source_path=source_str,
                    source_sha256=source_sha256,
                    source_size=source_size,
                    archive_key=key,
                    body_sha256=expected_body_sha256,
                    recorded_at=recorded_at,
                    recorded_by=effective_caller,
                )
            except Exception as error:
                raise NeonCaptureError('archive_write_failed', f'{session_id}: history_captures write failed: {error}') from None

        return {
            'session_id': session_id,
            'engine': 'antigravity',
            'engine_session_id': recorded_esid,
            'status': 'captured',
            'source_path': source_str,
            'source_sha256': source_sha256,
            'source_size': source_size,
            'archive_key': key,
            'body_sha256': expected_body_sha256,
            'recorded_at': recorded_at,
            'recorded_by': effective_caller,
            'written': written,
        }


@dataclass
class Transcript:
    key: str
    path: Path
    native_uuid: str
    parent_key: str | None = None
    labels: dict | None = None


@dataclass
class Metrics:
    opencode_gets: int = 0


def _room_data(answer, *, missing=False):
    if answer['ok'] is True:
        return answer['data']
    if missing and answer['error']['code'] == 'not_found':
        return None
    raise RuntimeError('Room refused: ' + compact(answer['error']))


class Sources:
    """Native byte readers; injected collaborators never replace a repository module."""

    def __init__(self, projects=None, *, opencode=None, room=None):
        self.projects = Path.home() / '.claude/projects' if projects is None else Path(projects)
        self.opencode = oc_client if opencode is None else opencode
        self.room = room
        self.metrics = Metrics()

    # @beacon[
    #   id=opc-history@Sources.transcripts,
    #   slice_labels=opc-history,opc-engine-stores,
    #   kind=ast,
    #   comment=Enumerate native Claude byte paths with loud directory read failures; optional metadata errors remain explicit display facts without blocking conversation capture, and internal geometry supplies archival keys only, never managed attribution or lifecycle.,
    # ]
    def transcripts(self, *, refresh=False):
        found = {}
        for project in sorted(self.projects.iterdir()):
            if not stat.S_ISDIR(project.stat().st_mode):
                continue
            for entry in sorted(project.iterdir()):
                mode = entry.stat().st_mode
                if stat.S_ISREG(mode) and entry.suffix == '.jsonl':
                    try:
                        native = str(uuid.UUID(entry.stem))
                    except ValueError:
                        continue
                    key = 'claude:cc-' + native
                    found[key] = Transcript(key, entry, native)
                elif stat.S_ISDIR(mode):
                    try:
                        native = str(uuid.UUID(entry.name))
                    except ValueError:
                        continue
                    try:
                        children = sorted((entry / 'subagents').iterdir())
                    except FileNotFoundError:
                        continue
                    for path in children:
                        if not path.name.startswith('agent-') or path.suffix != '.jsonl':
                            continue
                        if not stat.S_ISREG(path.stat().st_mode):
                            continue
                        parent, labels = 'claude:cc-' + native, {}
                        try:
                            labels = json.loads(path.with_suffix('.meta.json').read_text(encoding='utf-8'))
                        except FileNotFoundError:
                            pass
                        except (OSError, ValueError) as error:
                            labels = {'metadata_error': f'{type(error).__name__}: {error}'}
                        if not isinstance(labels, dict):
                            labels = {'metadata_error': 'subagent metadata is not an object'}
                        key = parent + '/' + path.stem
                        found[key] = Transcript(key, path, native, parent, labels)
        return found

    def child_links(self):
        links = {}
        for transcript in self.transcripts().values():
            if transcript.parent_key is None:
                continue
            tool = transcript.labels.get('toolUseId')
            if isinstance(tool, str):
                links.setdefault(transcript.parent_key, {})[tool] = transcript.key
        return links

    def opencode_sessions(self):
        self.metrics.opencode_gets += 1
        return self.opencode.oc_sessions()

    def opencode_session(self, sid):
        self.metrics.opencode_gets += 1
        return self.opencode.oc_session(sid)

    def opencode_messages(self, sid):
        self.metrics.opencode_gets += 1
        return self.opencode.oc_messages(sid)

    def live_witness(self, row):
        if row['backend'] == 'opencode':
            info = self.opencode_session(row['id'])
            return opencode_witness(info, self.opencode_messages(row['id']))
        if row['backend'] == 'claude':
            transcript = self.transcripts().get(row['key'])
            if transcript is None:
                raise FileNotFoundError(row['key'])
            return claude_transcript_witness(transcript.path)
        if row['backend'] == 'antigravity':
            with _opened_room(self.room) as room:
                source = _room_data(room.session(row['id'], live=False))
                return reduce_antigravity(source['transcript_path'],
                    engine_session_id=source['engine_session_id'], host_session_id=source['id']).witness
        raise ValueError(f"unknown stored backend: {row['backend']}")


@contextmanager
def _opened_room(room=None):
    if room is not None:
        yield room
        return
    from engine.room import Room
    owned = Room.open()
    try:
        yield owned
    finally:
        owned.store.close()


# @beacon[
#   id=opc-history@compact_facts,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read optional compact facts from native or validated original transcript bytes through usage_db_turns or an injected reader without host receipts; unexpected failures are explicit facts_error entries while conversation body capture stays independent.,
# ]
def compact_facts(backend, key, *, path=None, record=None, info=None,
                  messages=None, sources=None, errors=None, facts_reader=None,
                  transcript_bytes=None, source='live'):
    try:
        if facts_reader is None:
            import usage_db_turns as facts_reader
        sid = key.split(':', 1)[1]
        if backend == 'claude':
            stream = io.BytesIO(transcript_bytes) if transcript_bytes is not None else Path(path).open('rb')
            with stream:
                result = facts_reader.claude_facts(
                    stream, sid, subagent='/agent-' in sid, source=source)
        elif backend == 'opencode':
            result = facts_reader.opencode_facts(sid, info, messages, source=source)
        else:
            return None
        result.pop('warnings', None)
        return result
    except Exception as error:
        if errors is None:
            raise
        errors.append({'key': key, 'error': f'{type(error).__name__}: {error}'})
        return None


def _facts_row(key, facts):
    raw = compact(facts, sort_keys=True).encode('utf-8')
    return {'key': key, 'version': facts.get('v', 1), 'codec': 'zlib-json',
            'body': zlib.compress(raw, 6), 'sha256': hashlib.sha256(raw).hexdigest()}


def _original_facts(con, row, settings, errors):
    """Recover optional facts from the exact validated Claude or OpenCode original."""
    if row['backend'] not in ('claude', 'opencode'):
        return None
    main = row
    if row['backend'] == 'claude' and row['parent_key'] is not None:
        main = con.execute('SELECT * FROM sessions WHERE key=?', (row['parent_key'],)).fetchone()
        if main is None:
            raise ValueError('the original parent is not archived')
    original = read_original(original_path(settings, main))
    if row['backend'] == 'opencode':
        if opencode_witness(original['info'], original['messages']) != row['witness']:
            raise ValueError('the original witness differs from the archived capture')
        return compact_facts('opencode', row['key'], info=original['info'],
            messages=original['messages'], source='original', errors=errors)
    witness = original['manifest']['witnesses'][row['key']]
    if witness != json.loads(row['witness']):
        raise ValueError('the original witness differs from the archived capture')
    ref = session_ids.parse_session_id(row['id'])
    suffix = (ref.native_id + '/subagents/agent-' + ref.agent_id + '.jsonl'
              if ref.agent_id is not None else ref.native_id + '.jsonl')
    names = [name for name in original['transcripts']
             if '/'.join(name.split('/')[2:]) == suffix]
    if len(names) != 1:
        raise ValueError('the original does not identify exactly one transcript')
    return compact_facts('claude', row['key'], transcript_bytes=original['members'][names[0]],
                         source='original', errors=errors)


# @beacon[
#   id=opc-history@backfill_facts,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Explicitly fill missing optional facts from a matching native witness or the exact validated Claude or OpenCode original; report source errors, preserve bodies and legacy authorship, and mark the affected backup period stale in the same transaction.,
# ]
def backfill_facts(con, settings, *, sources=None, batch=20, limit=None):
    """Explicit optional-facts backfill; no live attribution or speaker backfill."""
    sources = Sources() if sources is None else sources
    rows = list(con.execute('SELECT s.* FROM sessions s LEFT JOIN facts f ON f.key=s.key '
                            'WHERE f.key IS NULL ORDER BY s.key'))
    rows = rows if limit is None else rows[:limit]
    report = {'written': 0, 'facts_error': [], 'no_source': []}
    for row in rows:
        try:
            facts = None
            try:
                if sources.live_witness(row) == row['witness']:
                    if row['backend'] == 'claude':
                        transcript = sources.transcripts()[row['key']]
                        facts = compact_facts('claude', row['key'], path=transcript.path,
                                              errors=report['facts_error'])
                    elif row['backend'] == 'opencode':
                        info = sources.opencode_session(row['id'])
                        messages = sources.opencode_messages(row['id'])
                        facts = compact_facts('opencode', row['key'], info=info,
                                              messages=messages, errors=report['facts_error'])
            except Exception as error:
                report['facts_error'].append({'key': row['key'], 'source': 'live', 'error': str(error)})
            if facts is None:
                facts = _original_facts(con, row, settings, report['facts_error'])
            if facts is None:
                report['no_source'].append(row['key'])
                continue
            con.execute('BEGIN IMMEDIATE')
            try:
                _upsert(con, 'facts', FACTS_COLUMNS, _facts_row(row['key'], facts))
                stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))
                stale.add(period_for(row['created_at'], settings.export_grain))
                meta_set(con, 'export_stale_periods', compact(sorted(stale)))
                con.commit()
                report['written'] += 1
            except BaseException:
                con.rollback()
                raise
        except Exception as error:
            report['facts_error'].append({'key': row['key'], 'error': str(error)})
    return report


# @beacon[
#   id=opc-history@clear_unauthored_mail_turns,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Explicit V4 Manager session_turns maintenance act: matches (session.id, turn_id) against Room.messages(passed_to=session.id, state='passed'|'not known') with sender IS NULL and author_kind IS NULL; dry-run reads without locks or writes, while apply sets author_kind from dan to unknown_legacy, advances sessions.archived_at, and marks affected export periods stale in one BEGIN IMMEDIATE transaction under history_lock and history_session_locks.,
# ]
def clear_unauthored_mail_turns(
    con,
    settings=None,
    *,
    room=None,
    apply=False,
    _lock_held=False,
):
    """Correct V4 Manager session_turns rows matching null-author Mail deliveries to unknown_legacy."""
    settings = oc_history_settings.load() if settings is None else settings
    if con is None:
        return {
            'dry_run': not apply,
            'sessions_scanned': 0,
            'sessions_matched': 0,
            'rows_matched': 0,
            'rows_updated': 0,
            'periods': [],
            'stale_periods_marked': [],
            'sessions': [],
            'matched': [],
        }

    with ExitStack() as lock_stack:
        if apply and not _lock_held:
            lock_stack.enter_context(
                history_lock(settings, 'clear-unauthored-mail-turns', blocking=False)
            )

        sessions = list(con.execute(
            "SELECT key, id, chosen_name, created_at, archived_at, pruned_at "
            "FROM sessions WHERE role='manager' AND archive_version=4 ORDER BY key"
        ))

        matched = []
        session_summaries = []
        with ExitStack() as room_stack:
            reading = room
            if reading is None:
                from engine.room import Room
                owned_room = Room.open()
                room_stack.callback(owned_room.store.close)
                reading = owned_room

            for session in sessions:
                turns = list(con.execute(
                    "SELECT seq, turn_id, ts FROM session_turns "
                    "WHERE key=? AND role='user' AND author_kind='dan' "
                    "AND turn_id IS NOT NULL AND turn_id != '' ORDER BY seq",
                    (session['key'],),
                ))
                if not turns:
                    continue
                unauthored = {}
                for state in ('passed', 'not known'):
                    cursor = None
                    while True:
                        page = reading.messages(
                            passed_to=session['id'],
                            state=state,
                            limit=500,
                            cursor=cursor,
                        )
                        if not isinstance(page, dict) or page.get('ok') is not True:
                            raise RuntimeError(
                                'Room messages refused: '
                                + compact(page.get('error') if isinstance(page, dict) else page)
                            )
                        for msg in page.get('items') or ():
                            native_id = msg.get('native_id')
                            if (
                                msg.get('sender') is None
                                and msg.get('author_kind') is None
                                and isinstance(native_id, str)
                                and native_id
                            ):
                                unauthored.setdefault(native_id, (msg.get('id'), state))
                        if not page.get('has_more'):
                            break
                        cursor = page.get('next_cursor')
                        if not cursor:
                            raise RuntimeError(
                                f"Room messages returned has_more without next_cursor "
                                f"for {session['id']!r} ({state})"
                            )
                if not unauthored:
                    continue
                period = period_for(session['created_at'], settings.export_grain)
                session_count = 0
                for turn in turns:
                    found = unauthored.get(turn['turn_id'])
                    if found is None:
                        continue
                    msg_id, msg_state = found
                    matched.append({
                        'key': session['key'],
                        'session_id': session['id'],
                        'chosen_name': session['chosen_name'],
                        'seq': turn['seq'],
                        'turn_id': turn['turn_id'],
                        'ts': turn['ts'],
                        'period': period,
                        'message_id': msg_id,
                        'message_state': msg_state,
                    })
                    session_count += 1
                if session_count:
                    session_summaries.append({
                        'key': session['key'],
                        'id': session['id'],
                        'chosen_name': session['chosen_name'],
                        'period': period,
                        'matched_rows': session_count,
                        'old_archived_at': session['archived_at'],
                        'new_archived_at': None,
                    })

        periods = sorted({item['period'] for item in session_summaries})
        if not apply or not matched:
            return {
                'dry_run': not apply,
                'sessions_scanned': len(sessions),
                'sessions_matched': len(session_summaries),
                'rows_matched': len(matched),
                'rows_updated': 0,
                'periods': periods,
                'stale_periods_marked': [],
                'sessions': session_summaries,
                'matched': matched,
            }

        touched_keys = [item['key'] for item in session_summaries]
        with history_session_locks(
            settings, touched_keys, 'clear-unauthored-mail-turns', blocking=False
        ):
            con.execute('BEGIN IMMEDIATE')
            try:
                now = now_ms()
                rows_updated = 0
                updated_by_key = {}
                for item in matched:
                    cur = con.execute(
                        "UPDATE session_turns SET author_kind='unknown_legacy' "
                        "WHERE key=? AND seq=? AND turn_id=? AND role='user' AND author_kind='dan'",
                        (item['key'], item['seq'], item['turn_id']),
                    )
                    if cur.rowcount:
                        rows_updated += cur.rowcount
                        updated_by_key[item['key']] = (
                            updated_by_key.get(item['key'], 0) + cur.rowcount
                        )
                touched_periods = set()
                for summary in session_summaries:
                    key = summary['key']
                    if not updated_by_key.get(key):
                        continue
                    current = con.execute(
                        'SELECT created_at, archived_at, pruned_at FROM sessions WHERE key=?',
                        (key,),
                    ).fetchone()
                    new_archived_at = max(
                        now,
                        current['archived_at'] + 1,
                        (current['pruned_at'] or 0) + 1,
                    )
                    con.execute(
                        'UPDATE sessions SET archived_at=? WHERE key=?',
                        (new_archived_at, key),
                    )
                    summary['old_archived_at'] = current['archived_at']
                    summary['new_archived_at'] = new_archived_at
                    touched_periods.add(period_for(current['created_at'], settings.export_grain))
                stale_marked = sorted(touched_periods)
                if stale_marked:
                    stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))
                    stale.update(stale_marked)
                    meta_set(con, 'export_stale_periods', compact(sorted(stale)))
                con.commit()
            except BaseException:
                if con.in_transaction:
                    con.rollback()
                raise

        return {
            'dry_run': False,
            'sessions_scanned': len(sessions),
            'sessions_matched': len(session_summaries),
            'rows_matched': len(matched),
            'rows_updated': rows_updated,
            'periods': periods,
            'stale_periods_marked': stale_marked,
            'sessions': session_summaries,
            'matched': matched,
        }


def refresh_unit(con, key, ledger=None, telemetry=None, at=None):
    members = list(con.execute('SELECT created_at,last_at,cost_usd,backend FROM sessions '
                               'WHERE unit_key=?', (key,)))
    if not members:
        con.execute('DELETE FROM units WHERE unit_key=?', (key,))
        return
    core = key[len('program:'):] if key.startswith('program:') else None
    costs = [row['cost_usd'] for row in members if row['cost_usd'] is not None]
    _upsert(con, 'units', UNIT_COLUMNS, {
        'unit_key': key, 'kind': 'program' if core is not None else 'session',
        'program_core': core, 'first_at': _present_min(row['created_at'] for row in members),
        'last_at': _present_max(row['last_at'] for row in members), 'sessions': len(members),
        'cost_usd': sum(costs) if costs else None,
        'backends_json': compact(sorted({row['backend'] for row in members})),
        'sealed_at': None, 'seal': None, 'telemetry_json': None,
        'archived_at': now_ms() if at is None else at})


def _older_capture(new, old):
    """Order only comparable native witnesses with recorded clocks or byte prefixes."""
    new, old = json.loads(new), json.loads(old)
    if new['kind'] != old['kind']:
        return False
    if new['kind'] == 'claude-transcript':
        return new['mtime_ns'] < old['mtime_ns'] or (
            new['ino'] == old['ino'] and new['size'] < old['size'])
    if new['kind'] == 'opencode-session':
        names = ('time_updated', 'messages', 'time_idle')
        if all(type(value.get(name)) is int for value in (new, old) for name in names):
            return tuple(new[name] for name in names) < tuple(old[name] for name in names)
    if new['kind'] == 'antigravity-transcript':
        return len(new['records']) < len(old['records']) and (
            old['records'][:len(new['records'])] == new['records'])
    return False


# @beacon[
#   id=opc-history@write_session,
#   slice_labels=opc-history,opc-data-map,
#   kind=ast,
#   comment=Publish classifier-free native turns and optional facts with their offline aggregate in one archive.sqlite3 transaction (taking per-key history_session_locks when _session_locked=False): returns False strictly on exact witness match, raises ArchiveWriteRefused on older_capture, ignores retired legacy pruned_at, clears pruned_at to NULL, and advances archived_at past both old archived_at and legacy pruned_at.,
# ]
def write_session(con, row, reduced, *, ledger=None, unit_telemetry=None, settings=None, _session_locked=False):
    settings = oc_history_settings.load() if settings is None else settings
    row = dict(row)
    row.update(first_at=next((item['ts'] for item in reduced.turns if item['ts'] is not None), None),
        cost_usd=reduced.cost, tokens_json=compact(reduced.tokens) if reduced.tokens is not None else None,
        models_json=compact(list(dict.fromkeys(t['model'] for t in reduced.turns if 'model' in t))),
        levels_json=compact(list(dict.fromkeys(t['effort'] for t in reduced.turns if 'effort' in t))),
        turns=len(reduced.turns), turn_facts_json=compact(reduced.facts),
        notes_json=compact(reduced.notes), raw_bytes=reduced.raw_bytes,
        witness=reduced.witness, archive_version=ARCHIVE_VERSION, telemetry_json=None, cwd=None)
    row = _prepare_session_row(row)
    body = compact(reduced.turns).encode('utf-8')
    compressed = zlib.compress(body, 6)
    row.update(body_sha256=hashlib.sha256(body).hexdigest(), body_bytes=len(compressed))
    with ExitStack() as lock_stack:
        if not _session_locked:
            lock_stack.enter_context(history_session_locks(settings, [row['key']], 'archive', blocking=False))
        con.execute('BEGIN IMMEDIATE')
        try:
            old = con.execute('SELECT * FROM sessions WHERE key=?', (row['key'],)).fetchone()
            if old is not None and old['witness'] == row['witness']:
                con.rollback()
                return False
            if old is not None and _older_capture(row['witness'], old['witness']):
                con.rollback()
                raise ArchiveWriteRefused(
                    'older_capture',
                    f"{row['key']}: incoming capture is older than archived witness",
                )
            row['archived_at'] = max(
                now_ms(),
                (old['archived_at'] + 1) if old is not None else 0,
                ((old['pruned_at'] or 0) + 1) if old is not None else 0,
            )
            row['pruned_at'] = None
            row['restored_at'] = old['restored_at'] if old is not None else None
            if old is not None and period_for(old['created_at']) != period_for(row['created_at']):
                _remember_export_periods(con, [period_for(value, grain)
                    for value in (old['created_at'], row['created_at']) for grain in ('month', 'year')])
            _upsert(con, 'sessions', SESSION_COLUMNS, row)
            _upsert(con, 'bodies', ('key', 'codec', 'body'),
                    {'key': row['key'], 'codec': 'zlib-json', 'body': compressed})
            con.execute('DELETE FROM session_turns WHERE key=?', (row['key'],))
            if reduced.compact is not None:
                _upsert(con, 'facts', FACTS_COLUMNS, _facts_row(row['key'], reduced.compact))
            else:
                con.execute('DELETE FROM facts WHERE key=?', (row['key'],))
            refresh_unit(con, row['unit_key'], at=row['archived_at'])
            if old is not None and old['unit_key'] != row['unit_key']:
                refresh_unit(con, old['unit_key'], at=row['archived_at'])
            con.commit()
            return True
        except BaseException:
            if con.in_transaction:
                con.rollback()
            raise


def cheap_match(old, *, path=None, info=None):
    if old is None:
        return False
    if path is not None:
        return old['witness'] == claude_transcript_witness(path)
    times, witness = info.get('time') or {}, json.loads(old['witness'])
    return witness.get('kind') == 'opencode-session' and (
        witness.get('time_updated'), witness.get('time_idle')) == (
        times.get('updated'), times.get('idle'))


@dataclass
class Selection:
    program: str | None = None
    sessions: set | None = None
    all: bool = False
    dry_run: bool = False


def _program_core(handle):
    if handle is None:
        return None
    if not isinstance(handle, str) or re.fullmatch(r'\[ap:[A-Z0-9]{6}\]', handle) is None:
        raise ValueError(f'Room program is not a canonical handle: {handle!r}')
    return handle[4:-1]


# @beacon[
#   id=opc-history@_room_names,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read every active session-prefixed name-mark page through Room's subject_prefix='session:' selector and map its exact session subject; no engine-prefix routing, mark-store bypass or migration fallback.,
# ]
def _room_names(room):
    names, cursor = {}, None
    while True:
        page = room.marks(kind='name', subject_prefix='session:', limit=100, cursor=cursor)
        if page['ok'] is not True:
            raise RuntimeError('Room name marks refused: ' + compact(page['error']))
        for row in page['items']:
            subject = row['subject']
            if subject.startswith('session:'):
                names[subject[len('session:'):]] = row['value']
        if not page['has_more']:
            return names
        cursor = page['next_cursor']


def _opencode_chain(info, by_id):
    chain, seen, current = [], set(), info
    while current is not None:
        sid = current['id']
        if sid in seen:
            raise ValueError('native OpenCode parent cycle')
        seen.add(sid)
        chain.append(sid)
        parent = current.get('parentID')
        if parent is None:
            break
        if parent not in by_id:
            chain.append(parent)
            break
        current = by_id[parent]
    return chain


def _archive_row(key, backend, ident, core, reduced, **fields):
    return {'key': key, 'unit_key': 'program:' + core if core is not None else 'session:' + key,
            'backend': backend, 'id': ident, 'program_core': core, 'kind': 'session',
            'role': None, 'socket': None, 'cwd': None, 'manager_session': None,
            'close_reason': None, 'outcome': None, 'chosen_name': None,
            'created_at': reduced.created_at, 'last_at': reduced.last_at, **fields}


# @beacon[
#   id=opc-history@archive,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Copy native conversations with Room attribution and exact marks under the existing history lock. Preserve capture's canonical purge checks and archive-write refusals; Neon inventory joins running sessions, all stopped pages and active purge targets, reading canonical Room.purge disposition before any transcript_path check or file access (skipping purged/deleting on unscoped runs, refusing on explicit selection, failing closed on unreadable Room) and reporting unpurged missing transcript paths without a fallback or new lock.,
# ]
def archive(con, selection, *, sources=None, room=None, settings=None, engine_store=None,
            recorded_by=None, require_caller=False, env=None, _lock_held=False):
    settings = oc_history_settings.load() if settings is None else settings
    sources = Sources(room=room) if sources is None else sources
    if require_caller and not selection.dry_run:
        recorded_by = attest_history_caller(
            'oc-history-capture',
            'history_capture',
            store=engine_store,
            room=room if room is not None else sources.room,
            env=env,
            caller=recorded_by,
        )
    with (nullcontext() if (selection.dry_run or _lock_held) else history_lock(settings, 'archive', blocking=False)):
        return _archive_body(
            con, selection, sources=sources, room=room, settings=settings,
            engine_store=engine_store, recorded_by=recorded_by, env=env,
        )


def _archive_body(con, selection, *, sources, room, settings, engine_store, recorded_by, env):
    report = {'archived': 0, 'unchanged': 0, 'failed': 0, 'skipped': 0,
              'written': [], 'failures': [], 'source_failures': [], 'facts_error': [],
              'incomplete': [], 'deferred': [], 'unresolved': [],
              'neon_without_transcript_path': [],
              'source_counts': {'claude': 0, 'subagents': 0, 'opencode': 0, 'antigravity': 0}}
    start, wanted = time.perf_counter(), selection.sessions
    old = {row['key']: dict(row) for row in con.execute('SELECT * FROM sessions')} if con is not None else {}
    found = set()

    def failure(key, error):
        if isinstance(error, IncompleteTranscript):
            report['incomplete'].append(key)
            return
        if isinstance(error, NeonCaptureError):
            code = error.code
        elif isinstance(error, ArchiveWriteRefused):
            code = 'archive_write_refused'
        elif isinstance(error, oc_client.OpenCodeError):
            code = 'opencode_http_' + str(error.status)
        elif isinstance(error, FileNotFoundError):
            code = 'source_missing_during_capture'
        else:
            code = 'source_unreadable'
        report['failed'] += 1
        report['failures'].append({'key': key, 'code': code, 'reason': str(error)})

    with _opened_room(room if room is not None else sources.room) as reading:
        def save(row, reduced):
            if selection.program is not None and row['program_core'] != selection.program:
                return
            previous = old.get(row['key'])
            if previous is not None and previous['witness'] == reduced.witness:
                report['unchanged'] += 1
                return
            purge_sid = (
                row['parent_key'].split(':', 1)[1]
                if (row['backend'] == 'claude' and row.get('parent_key'))
                else row['id']
            )
            refusal = _canonical_purge_refusal(reading, purge_sid)
            if refusal is not None:
                pstate, pmsg = refusal
                if wanted is not None:
                    failure(row['key'], ArchiveWriteRefused(pstate, f"{row['key']}: {pmsg}"))
                else:
                    report['skipped'] += 1
                return
            if selection.dry_run:
                report['written'].append(row['key'])
                report['archived'] += 1
                return
            try:
                written = write_session(con, row, reduced, settings=settings)
            except HistoryBusy:
                report['deferred'].append(row['key'])
                report['skipped'] += 1
                return
            except ArchiveWriteRefused as error:
                failure(row['key'], error)
                return
            report['archived' if written else 'unchanged'] += 1
            if written:
                report['written'].append(row['key'])

        names = _room_names(reading)
        try:
            transcripts = sources.transcripts()
            links = sources.child_links()
        except Exception as error:
            transcripts, links = {}, {}
            failure('claude:*', error)
        for transcript in transcripts.values():
            key = transcript.key
            if wanted is not None and key not in wanted:
                continue
            found.add(key)
            report['source_counts']['claude'] += 1
            subagent = transcript.parent_key is not None
            report['source_counts']['subagents'] += int(subagent)
            try:
                managed = _room_data(reading.session('cc-' + transcript.native_uuid, live=False),
                                     missing=True)
                core = _program_core(managed['program']) if managed is not None else None
                if cheap_match(old.get(key), path=transcript.path):
                    report['unchanged'] += 1
                    continue
                reduced = reduce_claude(transcript.path, subagent=subagent,
                    children=links.get(key), native_uuid=transcript.native_uuid)
                if subagent and transcript.labels.get('metadata_error') is not None:
                    reduced.notes['metadata_error'] = transcript.labels['metadata_error']
                    report['facts_error'].append({'key': key, 'source': 'optional Claude metadata',
                                                  'error': transcript.labels['metadata_error']})
                reduced.compact = compact_facts('claude', key, path=transcript.path,
                                                errors=report['facts_error'])
                source = ({'kind': 'claude_subagent', 'parent_uuid': transcript.native_uuid,
                           'agent_id': transcript.path.stem.removeprefix('agent-')}
                          if subagent else {'kind': 'claude_transcript'})
                save(_archive_row(key, 'claude', key.split(':', 1)[1], core, reduced,
                    parent_key=transcript.parent_key, kind='subagent' if subagent else 'session',
                    role=managed['role'] if managed is not None and not subagent else None,
                    socket=managed['socket'] if managed is not None and not subagent else None,
                    chosen_name=names.get(key.split(':', 1)[1]) if not subagent else None,
                    title=(transcript.labels.get('description') or transcript.path.stem)
                          if subagent else transcript.path.stem,
                    source_json=compact(source)), reduced)
            except Exception as error:
                failure(key, error)
        try:
            infos = sources.opencode_sessions()
            by_id = {info['id']: info for info in infos}
        except Exception as error:
            by_id = {}
            failure('opencode:*', error)
        for sid, info in by_id.items():
            key = 'opencode:' + sid
            if wanted is not None and key not in wanted:
                continue
            found.add(key)
            report['source_counts']['opencode'] += 1
            try:
                answer = _room_data(reading.session_chain(_opencode_chain(info, by_id)))
                managed = answer if answer['found'] else None
                direct = managed is not None and managed['id'] == sid
                core = _program_core(managed['program']) if managed is not None else None
                if cheap_match(old.get(key), info=info):
                    report['unchanged'] += 1
                    continue
                messages = sources.opencode_messages(sid)
                reduced = reduce_opencode(info, messages)
                reduced.compact = compact_facts('opencode', key, info=info,
                    messages=messages, errors=report['facts_error'])
                save(_archive_row(key, 'opencode', sid, core, reduced,
                    parent_key='opencode:' + info['parentID'] if info.get('parentID') is not None else None,
                    kind='subagent' if info.get('parentID') is not None else 'session',
                    role=managed['role'] if direct else None, socket=managed['socket'] if direct else None,
                    title=info.get('title'), chosen_name=names.get(sid),
                    source_json=compact({'kind': 'opencode_session', 'id': sid,
                                         'parentID': info.get('parentID')})), reduced)
            except Exception as error:
                failure(key, error)
        neon_candidates = []
        if wanted is None:
            try:
                neon_candidates = _neon_inventory_from_room(reading)
            except Exception as error:
                failure('antigravity:*', error)
        else:
            for key in sorted(k for k in wanted if k.partition(':')[0] == 'antigravity'):
                sid = key.split(':', 1)[1]
                found.add(key)
                try:
                    managed = _room_data(reading.session(sid, live=False))
                    neon_candidates.append((sid, managed))
                except Exception as error:
                    report['source_counts']['antigravity'] += 1
                    failure(key, error)
        with ExitStack() as neon_stack:
            effective_store = engine_store if _writable_store(engine_store) else None
            if effective_store is None:
                candidate_store = getattr(reading, 'store', None)
                if _writable_store(candidate_store):
                    effective_store = candidate_store
            for sid, managed in neon_candidates:
                key = 'antigravity:' + sid
                found.add(key)
                report['source_counts']['antigravity'] += 1
                core = _program_core(managed['program']) if managed is not None else None
                if selection.program is not None and core != selection.program:
                    continue
                try:
                    refusal = _canonical_purge_refusal(reading, sid)
                except Exception as error:
                    failure(key, NeonCaptureError('archive_write_failed', f'{key}: {error}'))
                    continue
                if refusal is not None:
                    pstate, pmsg = refusal
                    if wanted is not None:
                        failure(key, ArchiveWriteRefused(pstate, f'{key}: {pmsg}'))
                    else:
                        report['skipped'] += 1
                    continue
                tpath = managed.get('transcript_path')
                if not isinstance(tpath, str) or not tpath.strip():
                    if wanted is not None:
                        failure(key, NeonCaptureError('capture_source_missing', f'{sid}: transcript_path is not recorded'))
                    elif managed.get('boot_id') is not None:
                        report['neon_without_transcript_path'].append(sid)
                    continue
                try:
                    if selection.dry_run:
                        _, source_size, source_sha256, _ = _read_and_hash_neon_source(tpath, allow_incomplete=True)
                        decode_native = managed['engine_session_id'] or session_ids.parse_agy_id(sid)
                        reduced = reduce_antigravity(
                            tpath,
                            engine_session_id=decode_native,
                            host_session_id=sid,
                            allow_incomplete=True,
                        )
                        previous = old.get(key)
                        if previous is not None and previous['witness'] == reduced.witness:
                            report['unchanged'] += 1
                        else:
                            report['written'].append(key)
                            report['archived'] += 1
                        continue
                    existing_hc = None
                    if hasattr(reading, 'history_capture'):
                        hc_ans = reading.history_capture(sid)
                        if isinstance(hc_ans, dict) and hc_ans.get('ok') is True:
                            existing_hc = hc_ans.get('data')
                    previous = old.get(key)
                    if previous is not None and existing_hc is not None and existing_hc.get('status') == 'captured':
                        _, live_size, live_sha256, _ = _read_and_hash_neon_source(tpath, allow_incomplete=True)
                        if (
                            existing_hc.get('source_path') == tpath
                            and existing_hc.get('source_size') == live_size
                            and existing_hc.get('source_sha256') == live_sha256
                            and existing_hc.get('archive_key') == key
                            and existing_hc.get('body_sha256') == previous['body_sha256']
                        ):
                            report['unchanged'] += 1
                            continue
                    if effective_store is None and getattr(reading, 'store', None) is not None:
                        from engine.store import Store
                        store_path = getattr(reading.store, 'path', None)
                        owned_store = Store.open(store_path) if store_path is not None else Store.open()
                        neon_stack.callback(owned_store.close)
                        effective_store = owned_store
                    cap = capture_neon(
                        sid,
                        source_path=tpath,
                        engine_session_id=managed.get('engine_session_id'),
                        con=con,
                        settings=settings,
                        room=reading,
                        store=effective_store,
                        caller=recorded_by,
                        env=env,
                        under_purge_lock=False,
                        _session_locked=False,
                        _acquire_lock=False,
                        session_row=managed,
                        chosen_name=names.get(sid),
                        allow_incomplete=True,
                    )
                    if cap['written']:
                        report['archived'] += 1
                        report['written'].append(key)
                    else:
                        report['unchanged'] += 1
                except HistoryBusy:
                    report['deferred'].append(key)
                    report['skipped'] += 1
                except Exception as error:
                    failure(key, error)
        for key in sorted((wanted or set()) - found):
            failure(key, FileNotFoundError('no native byte source for ' + key))
    report['duration_seconds'] = time.perf_counter() - start
    report['metrics'] = vars(sources.metrics)
    return report


HISTORY_LOCK_NAME = 'history-run.lock'


class HistoryBusy(RuntimeError):
    def __init__(self, holder):
        self.holder = holder
        super().__init__('History lock is held: ' + compact(holder))


@contextmanager
def _history_file_lock(settings, verb, lock_name, *, blocking=False):
    """Exactly one immediate or kernel-blocking exclusive OS flock call, never a timed poll."""
    path = Path(settings.lock_dir) / lock_name
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raw = os.pread(fd, 4096, 0)
            try:
                holder = json.loads(raw) if raw else {'holder': 'not known'}
            except ValueError:
                holder = {'holder': 'not known'}
            raise HistoryBusy(holder) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, compact({'verb': verb, 'pid': os.getpid(),
            'since': datetime.now(timezone.utc).isoformat()}).encode('utf-8'), 0)
        try:
            yield
        finally:
            os.ftruncate(fd, 0)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# @beacon[
#   id=opc-history@history_lock,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Serialize every mutating History act (capture, archive, sweep, capture_neon, compact-month, purge, replan, restore) on the ONE non-reentrant OS flock: interactive acts raise HistoryBusy immediately, attested job:oc-history-sweep waits in the kernel with no local clock or wait cap.,
# ]
@contextmanager
def history_lock(settings, verb, *, blocking=False):
    with _history_file_lock(settings, verb, HISTORY_LOCK_NAME, blocking=blocking):
        yield


# @beacon[
#   id=opc-history@history_session_locks,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Take the exact sorted restored or published key closure through OS flocks; partial acquisitions unwind on HistoryBusy and exceptions, with no polling or inferred lock ownership.,
# ]
@contextmanager
def history_session_locks(settings, keys, verb, *, blocking=False):
    with ExitStack() as stack:
        for key in sorted(set(keys)):
            name = 'history-sessions/' + hashlib.sha256(key.encode('utf-8')).hexdigest() + '.lock'
            stack.enter_context(_history_file_lock(settings, verb, name, blocking=blocking))
        yield


def _run_receipt(con, verb, report):
    con.execute('BEGIN IMMEDIATE')
    try:
        meta_set(con, 'last_' + verb + '_at', now_ms())
        summary = sweep_summary(report) if verb == 'sweep' else capture_summary(report)
        meta_set(con, 'last_' + verb, compact(summary))
        con.commit()
    except BaseException:
        con.rollback()
        raise


# @beacon[
#   id=opc-history@capture,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Capture every changed native conversation with no idle cutoff under the unified non-blocking history_lock; attests I-13 job:oc-history-capture or aligned I-3 session caller when require_caller=True before any write, torn trailing records remain incomplete for this run only, missing sources and every OpenCode HTTP error remain failures, and no seal, trim or host action runs.,
# ]
def capture(con, settings=None, *, sources=None, room=None, engine_store=None,
            recorded_by=None, require_caller=False, env=None):
    settings = oc_history_settings.load() if settings is None else settings
    if require_caller:
        recorded_by = attest_history_caller(
            'oc-history-capture',
            'history_capture',
            store=engine_store,
            room=room if room is not None else getattr(sources, 'room', None),
            env=env,
            caller=recorded_by,
        )
    with history_lock(settings, 'capture', blocking=False):
        extra = {'engine_store': engine_store} if engine_store is not None else {}
        result = archive(
            con, Selection(), sources=sources, room=room, settings=settings,
            recorded_by=recorded_by, env=env, _lock_held=True, **extra)
        result['state'] = 'failed' if result['failed'] else 'partial' if result['unresolved'] else 'ok'
        _run_receipt(con, 'capture', result)
        return result


def _summary_text(value, length):
    """Keep the existing diagnostic projection separate from full result evidence."""
    if not isinstance(value, str):
        value = '' if value is None else '<' + type(value).__name__ + '>'
    return ''.join('\ufffd' if 0xD800 <= ord(char) <= 0xDFFF else char for char in value[:length])


def _summary_failures(items):
    projected = []
    for item in items[:20]:
        if isinstance(item, dict):
            reason = item.get('reason', item.get('error', item.get('detail', item.get('source'))))
            identities = [item[name] for name in ('target', 'key', 'id', 'source', 'period', 'feature')
                          if name in item]
        else:
            reason, identities = item, []
        projected.append({'reason': _summary_text(reason, 200), 'ids_count': len(identities),
                          'ids': [_summary_text(value, 48) for value in identities[:3]]})
        if isinstance(item, dict) and 'step' in item:
            projected[-1]['step'] = _summary_text(item['step'], 48)
    return projected


def capture_summary(result):
    summary = {key: result[key] for key in (
        'state', 'archived', 'unchanged', 'skipped', 'failed', 'source_counts',
        'duration_seconds') if key in result}
    for name in ('incomplete', 'deferred'):
        items = result.get(name, [])
        summary[name] = len(items)
        summary[name + '_ids'] = [_summary_text(value, 48) for value in items[:3]]
    null_neon = result.get('neon_without_transcript_path', [])
    summary['neon_without_transcript_path'] = len(null_neon)
    summary['neon_without_transcript_path_ids'] = [_summary_text(value, 48) for value in null_neon[:10]]
    for name in ('failures', 'source_failures', 'facts_error', 'unresolved'):
        items = result.get(name, [])
        summary[name] = _summary_failures(items)
        summary[name + '_count'] = len(items)
    return summary


# @beacon[
#   id=opc-history@sweep_summary,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Project observed capture and optional export/purge phases once for sweep stdout and both durable records; preserve exact counts with bounded failure causes and held counts without mutating operational results or exit truth.,
# ]
def sweep_summary(result):
    summary = capture_summary(result)
    exports = result.get('exports')
    if isinstance(exports, dict):
        summary['exports'] = {
            'exported': len(exports['exported']),
            'failures': _summary_failures(exports['failures']),
            'failures_count': len(exports['failures'])}
    purge = result.get('purge')
    if isinstance(purge, dict):
        summary['purge'] = {
            'recovered': len(purge.get('recovered', ())),
            'purged': len(purge.get('purged', ())),
            'withdrawn': len(purge.get('withdrawn', ())),
            'plan_returned': len(purge.get('plan_returned', ())),
            'planned': len(purge.get('planned', ())),
            'held': len(purge.get('held', ())),
            'notice_key': purge.get('notice_key'),
            'failures': _summary_failures(purge.get('failures', ())),
            'failures_count': len(purge.get('failures', ())),
        }
    return summary


# @beacon[
#   id=opc-history@write_trim_status,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Atomically publish the common bounded sweep projection with timestamps and held counts; OK follows the completed sweep state, while exceptions retain only observed phases and a bounded error without a completion receipt.,
# ]
def _write_trim_status(con, settings, result=None, *, error=None):
    summary = sweep_summary(result) if result is not None else {}
    purge = summary.get('purge')
    trimmed = purge['purged'] + purge['recovered'] if purge is not None else 0
    value = {**summary, 'at': datetime.now(timezone.utc).isoformat(),
             'last_sweep_at': meta_get(con, 'last_sweep_at'),
             'last_trim_at': now_ms() if trimmed > 0 else meta_get(con, 'last_trim_at'),
             'ok': error is None and summary.get('state') == 'ok',
             'error': _summary_text(str(error), 200) if error is not None else None}
    if purge is not None:
        value.update(trimmed=trimmed, held=purge['held'])
    if error is not None:
        value['state'] = 'failed'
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
#   id=opc-history@sweep,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Scheduled or interactive sweep: attests I-13 job:oc-history-sweep or aligned I-3 session caller before any write or purge when require_caller=True, takes history_lock(blocking=True) strictly for attested oc-history-sweep.service (blocking=False otherwise), captures Selection(), publishes fail-closed period images, and runs F2 3-step history_trim.sweep_purges under the held lock.,
# ]
def sweep(con, settings=None, *, sources=None, room=None, engine_store=None, blocking=None,
          env=None, opencode=None, antigravity_root=None, proc_root=None,
          claude_sessions_dir=None, tmp_root=None, boot_id_path=None, cgroup_root=None,
          recorded_by=None, require_caller=False):
    import history_trim

    settings = oc_history_settings.load() if settings is None else settings
    if require_caller:
        recorded_by = attest_history_caller(
            'oc-history-sweep',
            'purge_sweep',
            store=engine_store,
            room=room if room is not None else getattr(sources, 'room', None),
            env=env,
            caller=recorded_by,
        )
        eff_blocking = (recorded_by == 'job:oc-history-sweep') if blocking is None else bool(blocking)
    else:
        attested_sweep = history_trim.is_attested_sweep_unit(env=env)
        eff_blocking = attested_sweep if blocking is None else bool(blocking)
        if recorded_by is None and attested_sweep:
            recorded_by = 'job:oc-history-sweep'
    result = None
    with history_lock(settings, 'sweep', blocking=eff_blocking):
        try:
            extra = {'engine_store': engine_store} if engine_store is not None else {}
            result = archive(
                con, Selection(), sources=sources, room=room, settings=settings,
                recorded_by=recorded_by, env=env, _lock_held=True, **extra)
            result['exports'] = export_archive(con, settings)
            purge_res = history_trim.sweep_purges(
                con=con,
                settings=settings,
                sources=sources,
                room=room,
                store=engine_store,
                opencode=opencode,
                antigravity_root=antigravity_root,
                proc_root=proc_root,
                claude_sessions_dir=claude_sessions_dir,
                tmp_root=tmp_root,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
                caller=recorded_by,
                env=env,
                require_caller=require_caller,
                _lock_held=True,
            )
            result['purge'] = purge_res
            result['state'] = (
                'failed'
                if (result['failed'] or result['exports']['failures'] or purge_res['failures'])
                else ('partial' if result['unresolved'] else 'ok')
            )
            _run_receipt(con, 'sweep', result)
            if purge_res['purged'] or purge_res['recovered']:
                meta_set(con, 'last_trim_at', now_ms())
            _write_trim_status(con, settings, result)
            return result
        except BaseException as error:
            _write_trim_status(con, settings, result, error=error)
            raise


# @beacon[
#   id=opc-history@history_log,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Append a permanent History operation receipt in the configured archive directory and report write errors loudly; no rotating diagnostic or conversation-retention rule touches these receipts.,
# ]
def history_log(message, settings=None):
    settings = oc_history_settings.load() if settings is None else settings
    path = Path(settings.archive_path).parent / 'history-operations.log'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600),
                   'a', encoding='utf-8') as output:
        output.write(datetime.now(timezone.utc).isoformat() + ' history: ' + message + '\n')


# @beacon[
#   id=opc-history@period_for,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Route a clockless archived conversation to the explicit unknown period, never a file-time substitute or an invented epoch.,
# ]
def period_for(created_at, grain='month'):
    if created_at is None:
        return 'unknown'
    return datetime.fromtimestamp(created_at / 1000, timezone.utc).strftime(
        '%Y' if grain == 'year' else '%Y-%m')


def export_path(settings, created_at):
    return Path(settings.export_dir) / f'session-history-{period_for(created_at, settings.export_grain)}.jsonl.gz'


def _read_period(path):
    """Validate the entire existing image before deciding it is current or replacing it."""
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as source:
            values = [json.loads(line) for line in source]
    except FileNotFoundError:
        return None
    if not values or not isinstance(values[0], dict):
        raise ValueError(f'{path}: missing period header')
    header = values[0]
    if header.get('type') != 'header' or type(header.get('through')) is not int:
        raise ValueError(f'{path}: invalid period header')
    for value in values[1:]:
        if not isinstance(value, dict) or value.get('type') not in ('session', 'unit', 'facts', 'session_turns'):
            raise ValueError(f'{path}: invalid period line')
        if value['type'] == 'session':
            raw = compact(value['turns']).encode('utf-8')
            if not valid_turns(value['turns']) or hashlib.sha256(raw).hexdigest() != value['body_sha256']:
                raise ValueError(f'{path}: session body mismatch')
            if value['key'] != value['backend'] + ':' + value['id']:
                raise ValueError(f'{path}: session identity mismatch')
        elif value['type'] == 'unit':
            if not isinstance(value.get('unit_key'), str):
                raise ValueError(f'{path}: invalid unit')
        elif value['type'] == 'facts':
            raw = compact(value['facts'], sort_keys=True).encode('utf-8')
            if hashlib.sha256(raw).hexdigest() != value['sha256']:
                raise ValueError(f'{path}: facts hash mismatch')
        elif not isinstance(value.get('rows'), list):
            raise ValueError(f'{path}: invalid legacy turn rows')
    return values


def export_header(path):
    values = _read_period(path)
    return values[0] if values is not None else None


def _remember_export_periods(con, labels):
    known = set(json.loads(meta_get(con, 'export_periods') or '[]'))
    meta_set(con, 'export_periods', compact(sorted(known | set(labels))))


# @beacon[
#   id=opc-history@export_archive,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Publish whole month, year or unknown images from one read snapshot; validate existing gzip images fail-closed and carry never-seen sessions with their facts and legacy turn rows before atomic replacement, always removing this publication's own temporary file.,
# ]
def export_archive(con, settings=None, *, month=None):
    settings = oc_history_settings.load() if settings is None else settings
    folder, exported, failures = Path(settings.export_dir), [], []
    folder.mkdir(parents=True, exist_ok=True)
    pattern = '%Y' if settings.export_grain == 'year' else '%Y-%m'
    period_sql = f"COALESCE(strftime('{pattern}',s.created_at/1000.0,'unixepoch'),'unknown')"
    con.execute('BEGIN')
    try:
        known = {row[0] for row in con.execute('SELECT key FROM sessions')}
        periods = {row['period']: dict(row) for row in con.execute(f"""
            SELECT {period_sql} AS period,count(*) AS sessions,count(DISTINCT s.unit_key) AS units,
            max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0))) AS through
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key GROUP BY period""")}
        for label in json.loads(meta_get(con, 'export_periods') or '[]'):
            if label == 'unknown' or len(label) == (4 if settings.export_grain == 'year' else 7):
                periods.setdefault(label, {'period': label, 'sessions': 0, 'units': 0, 'through': 0})
        stale = set(json.loads(meta_get(con, 'export_stale_periods') or '[]'))
        for label, period in sorted(periods.items()):
            if month is not None and label != (month[:4] if settings.export_grain == 'year' else month):
                continue
            path, temp = folder / f'session-history-{label}.jsonl.gz', None
            try:
                prior = _read_period(path)
                header = prior[0] if prior is not None else None
                if header is not None and header.get('schema_version') == SCHEMA_VERSION and (
                    header['through'] >= period['through'] and
                    (header.get('sessions'), header.get('units')) == (period['sessions'], period['units'])
                    and label not in stale):
                    continue
                sessions = list(con.execute(f'SELECT s.* FROM sessions s WHERE {period_sql}=? ORDER BY s.key',
                                             (label,)))
                unit_keys = {row['unit_key'] for row in sessions}
                unseen = {row['key'] for row in prior or () if row.get('type') == 'session' and row['key'] not in known}
                carried = [row for row in prior or () if row.get('type') in ('session', 'facts', 'session_turns')
                           and row['key'] in unseen]
                carried_units = {row['unit_key'] for row in carried if row['type'] == 'session'} - unit_keys
                values = [{'type': 'header', 'archive': {'format': 'session-history-archive',
                    'format_version': 1, 'name': 'Session history ' + label,
                    'exported_at': datetime.now(timezone.utc).isoformat()},
                    'schema_version': SCHEMA_VERSION, 'archive_version': ARCHIVE_VERSION,
                    'month': label, 'sessions': period['sessions'], 'units': period['units'],
                    'through': period['through'], 'carried': len(unseen)}]
                values.extend(row for row in prior or () if row.get('type') == 'unit' and row['unit_key'] in carried_units)
                for unit_key in sorted(unit_keys):
                    unit = con.execute('SELECT * FROM units WHERE unit_key=?', (unit_key,)).fetchone()
                    values.append({'type': 'unit', **dict(unit)})
                values.extend(carried)
                for session in sessions:
                    row, turns = stored_turns(con, session['key'], _row=session)
                    values.append({'type': 'session', **dict(row), 'turns': turns})
                    legacy = [dict(t) for t in con.execute('SELECT * FROM session_turns WHERE key=? ORDER BY seq',
                                                          (session['key'],))]
                    if legacy:
                        values.append({'type': 'session_turns', 'key': session['key'],
                                       'provenance': 'archival-legacy', 'rows': legacy})
                    facts = con.execute('SELECT * FROM facts WHERE key=?', (session['key'],)).fetchone()
                    if facts is not None:
                        values.append({'type': 'facts', 'key': session['key'], 'version': facts['version'],
                            'sha256': facts['sha256'], 'facts': json.loads(zlib.decompress(facts['body']))})
                fd, temp = tempfile.mkstemp(prefix='.session-history-' + label + '-', suffix='.tmp', dir=folder)
                with os.fdopen(fd, 'wb') as raw:
                    with gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as output:
                        for value in values:
                            output.write((compact(value) + '\n').encode('utf-8'))
                    raw.flush()
                    os.fsync(raw.fileno())
                os.replace(temp, path)
                exported.append({'period': label, 'path': str(path), 'through': period['through'],
                                 'sessions': period['sessions'], 'units': period['units'],
                                 'bytes': path.stat().st_size})
            except Exception as error:
                failures.append({'period': label, 'reason': f'{type(error).__name__}: {error}'})
            finally:
                if temp is not None and os.path.exists(temp):
                    os.unlink(temp)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    if exported:
        meta_set(con, 'last_export_at', now_ms())
        meta_set(con, 'export_stale_periods', compact(sorted(stale - {item['period'] for item in exported})))
    return {'exported': exported, 'failures': failures}


# @beacon[
#   id=opc-history@compact_month,
#   slice_labels=opc-history,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Explicit month-body compaction attests its caller, holds the existing History lock and verifies the export image. Room must report every owning session stopped and every owning native purge purged before the short archive-body transaction; no retired close facts or native OFD locks are used.,
# ]
def compact_month(
    month,
    *,
    con=None,
    settings=None,
    room=None,
    store=None,
    exports=None,
    caller=None,
    env=None,
    require_caller=False,
):
    """Drop verified exported month bodies from archive.sqlite3 only once all owners are purged."""
    if not isinstance(month, str) or (month != 'unknown' and re.fullmatch(r'\d{4}-\d{2}', month) is None):
        raise ValueError(f'month must be YYYY-MM or unknown, got {month!r}')
    settings = oc_history_settings.load() if settings is None else settings

    with ExitStack() as stack:
        engine_store = store
        if engine_store is None and room is not None:
            candidate = getattr(room, 'store', None)
            if candidate is not None and hasattr(candidate, 'read_snapshot'):
                engine_store = candidate
        if require_caller:
            from engine.state import sessions as state_sessions
            if engine_store is None:
                from engine.store import Store
                engine_store = Store.open()
                stack.callback(engine_store.close)
            with engine_store.read_snapshot() as snap:
                class _SnapTx:
                    def execute(self, sql, args=()):
                        snap_rows = snap.read(sql, args)
                        class _Cur:
                            def fetchone(self):
                                return snap_rows[0] if snap_rows else None
                            def fetchall(self):
                                return list(snap_rows)
                        return _Cur()
                caller_row = state_sessions.check_caller(_SnapTx(), caller, env)
                caller = caller_row['id']

        stack.enter_context(history_lock(settings, 'compact-month', blocking=False))
        owned_con = con is None
        if owned_con:
            seed_missing(settings)
            con = open_archive(settings.archive_path)
            stack.callback(con.close)

        period_sql = "COALESCE(strftime('%Y-%m',s.created_at/1000.0,'unixepoch'),'unknown')"
        rows = [dict(r) for r in con.execute(
            f'SELECT s.* FROM sessions s JOIN bodies b ON b.key=s.key '
            f'WHERE {period_sql}=? ORDER BY s.key',
            (month,),
        )]
        if not rows:
            return {'ok': True, 'month': month, 'dropped': 0, 'keys': [], 'held': []}

        export_index = ExportIndex(settings) if exports is None else exports
        held = []
        for srow in rows:
            reason, found = export_index.session(srow)
            if found != (srow['witness'], srow['body_sha256']):
                held.append({'key': srow['key'], 'reason': f'export_unverified:{reason}'})
        if held:
            return {'ok': False, 'month': month, 'dropped': 0, 'keys': [], 'held': held}

        reading = room
        if reading is None:
            from engine.room import Room
            if engine_store is not None:
                reading = Room.over(engine_store)
            else:
                owned_room = Room.open()
                stack.callback(owned_room.store.close)
                reading = owned_room

        # Short read-only Room checks strictly BEFORE any archive.sqlite3 write transaction.
        for srow in rows:
            key = srow['key']
            backend = srow['backend']
            sid = srow['parent_key'].split(':', 1)[1] if (backend == 'claude' and srow.get('parent_key')) else srow['id']
            sess_ans = reading.session(sid, live=False)
            sess_data = None
            if not isinstance(sess_ans, dict):
                held.append({'key': key, 'reason': 'room_unreadable:session'})
                continue
            if sess_ans.get('ok') is True:
                sess_data = sess_ans['data']
                if sess_data.get('live_state') != 'stopped':
                    held.append({'key': key, 'reason': f'session_open:{sid}'})
                    continue
            elif (sess_ans.get('error') or {}).get('code') != 'not_found':
                held.append({'key': key, 'reason': 'room_unreadable:' + compact(sess_ans.get('error'))})
                continue

            purge_ans = reading.purge(sid)
            if not isinstance(purge_ans, dict):
                held.append({'key': key, 'reason': 'room_unreadable:purge'})
                continue
            if purge_ans.get('ok') is True:
                if purge_ans['data']['state'] != 'purged':
                    held.append({'key': key, 'reason': f"purge_not_purged:{sid}:{purge_ans['data']['state']}"})
                    continue
            elif (purge_ans.get('error') or {}).get('code') == 'not_found':
                if sess_data is not None:
                    held.append({'key': key, 'reason': f'purge_not_recorded:{sid}'})
                    continue
            else:
                held.append({'key': key, 'reason': 'room_unreadable:' + compact(purge_ans.get('error'))})
                continue

            if backend == 'antigravity':
                esid = (sess_data.get('engine_session_id') if sess_data is not None else None)
                if esid is None and isinstance(sid, str) and sid.startswith('foreign:antigravity:'):
                    esid = sid[len('foreign:antigravity:'):]
                if esid:
                    owners_ans = reading.sessions_by_engine_session_id(esid)
                    if not isinstance(owners_ans, dict) or owners_ans.get('ok') is not True:
                        held.append({'key': key, 'reason': 'room_unreadable:sessions_by_engine_session_id'})
                        continue
                    owner_held = False
                    for owner in owners_ans.get('items', ()):
                        if owner.get('engine') != 'antigravity':
                            continue
                        oid = owner['id']
                        if owner.get('live_state') != 'stopped':
                            held.append({'key': key, 'reason': f'owner_open:{oid}'})
                            owner_held = True
                            break
                        op_ans = reading.purge(oid)
                        if not isinstance(op_ans, dict) or op_ans.get('ok') is not True:
                            held.append({'key': key, 'reason': f'owner_purge_not_recorded:{oid}'})
                            owner_held = True
                            break
                        if op_ans['data']['state'] != 'purged':
                            held.append({'key': key, 'reason': f"owner_not_purged:{oid}:{op_ans['data']['state']}"})
                            owner_held = True
                            break
                    if owner_held:
                        continue
                    pn_ans = reading.purges_by_native('antigravity', esid)
                    if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
                        held.append({'key': key, 'reason': 'room_unreadable:purges_by_native'})
                        continue
                    for prow in pn_ans.get('items', ()):
                        if prow['state'] != 'purged':
                            held.append({'key': key, 'reason': f"native_purge_not_purged:{prow['target']}:{prow['state']}"})
                            break
            else:
                native_ids = [sid]
                if srow.get('native_uuid') and srow['native_uuid'] not in native_ids:
                    native_ids.append(srow['native_uuid'])
                for nid in native_ids:
                    pn_ans = reading.purges_by_native(backend, nid)
                    if not isinstance(pn_ans, dict) or pn_ans.get('ok') is not True:
                        held.append({'key': key, 'reason': 'room_unreadable:purges_by_native'})
                        break
                    blocked = False
                    for prow in pn_ans.get('items', ()):
                        if prow['state'] != 'purged':
                            held.append({'key': key, 'reason': f"native_purge_not_purged:{prow['target']}:{prow['state']}"})
                            blocked = True
                            break
                    if blocked:
                        break

        if held:
            return {'ok': False, 'month': month, 'dropped': 0, 'keys': [], 'held': held}

        keys = [srow['key'] for srow in rows]
        con.execute('BEGIN IMMEDIATE')
        try:
            for key in keys:
                con.execute('DELETE FROM bodies WHERE key=?', (key,))
            con.commit()
        except BaseException:
            con.rollback()
            raise
        return {'ok': True, 'month': month, 'dropped': len(keys), 'keys': keys, 'held': []}


class ExportIndex:
    """Read the current image directly; no eligibility cache or failure-to-empty coercion."""

    def __init__(self, settings):
        self.settings = settings

    def session(self, row):
        try:
            values = _read_period(export_path(self.settings, row['created_at']))
            if values is None:
                return 'export-missing', None
            for value in values:
                if value['type'] == 'session' and value['key'] == row['key']:
                    return 'export-stale', (value['witness'], value['body_sha256'])
            return 'export-stale', None
        except (OSError, ValueError, EOFError, UnicodeError, KeyError, AttributeError):
            return 'export-unreadable', None


def _valid_segments(segments, length):
    if not isinstance(segments, list):
        return False
    last = 0
    for segment in segments:
        if not isinstance(segment, dict) or set(segment) != {'kind', 'start', 'end', 'item_key'}:
            return False
        if segment['kind'] not in SEGMENT_KINDS or type(segment['start']) is not int or type(segment['end']) is not int:
            return False
        if not last <= segment['start'] <= segment['end'] <= length:
            return False
        if segment['item_key'] is not None and not isinstance(segment['item_key'], str):
            return False
        last = segment['end']
    return True


# @beacon[
#   id=opc-history@valid_turns,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Validate classifier-free native bodies and archival-legacy V1 through V4 shapes without recomputing authorship; exact native ids, tool previews and stored segment bounds remain checked.,
# ]
def valid_turns(turns):
    if not isinstance(turns, list):
        return False
    for seq, item in enumerate(turns):
        if not isinstance(item, dict) or list(item)[:4] != ['seq', 'role', 'ts', 'text']:
            return False
        if type(item['seq']) is not int or item['seq'] != seq or item['role'] not in ('user', 'assistant'):
            return False
        if (item['ts'] is not None and type(item['ts']) is not int) or not isinstance(item['text'], str):
            return False
        optional = (('id', 'tools', 'model', 'effort', 'end', 'author_kind', 'segments')
                    if item['role'] == 'assistant' else ('id', 'origin', 'end', 'author_kind', 'segments'))
        if list(item)[4:] != [name for name in optional if name in item]:
            return False
        if 'id' in item and not native_id(item['id']):
            return False
        if 'origin' in item and item['origin'] not in (
            'task-notification', 'interrupt', 'shell', 'queued', 'steer', 'relay', 'synthetic'):
            return False
        if 'end' in item and (not isinstance(item['end'], str) or not item['end']):
            return False
        if any(name in item and not isinstance(item[name], str) for name in ('model', 'effort')):
            return False
        if 'author_kind' in item and item['author_kind'] not in TURN_AUTHOR_KINDS:
            return False
        if 'segments' in item and not _valid_segments(item['segments'], len(item['text'])):
            return False
        if 'tools' in item:
            if not isinstance(item['tools'], list) or not item['tools']:
                return False
            for tool in item['tools']:
                if not isinstance(tool, dict) or list(tool) not in (
                    ['name', 'status', 'preview', 'child'], ['name', 'status', 'preview', 'child', 'id']):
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
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


_UNSET_BODY = object()


def stored_turns(con, key, *, _row=None, _inspect_text=None, _stored=_UNSET_BODY):
    row = _row if _row is not None else (
        con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone() if con is not None else None)
    if row is None:
        raise BodyUnreadable('not-archived')
    stored = con.execute('SELECT codec,body FROM bodies WHERE key=?', (key,)).fetchone() if _stored is _UNSET_BODY else _stored
    if stored is None:
        raise BodyUnreadable('body-missing')
    if type(row['archive_version']) is not int or not 1 <= row['archive_version'] <= ARCHIVE_VERSION:
        raise BodyUnreadable('version-unknown')
    try:
        if stored['codec'] != 'zlib-json':
            raise BodyUnreadable('body-corrupt')
        raw = zlib.decompress(stored['body'])
        if hashlib.sha256(raw).hexdigest() != row['body_sha256']:
            raise BodyUnreadable('body-corrupt')
        if _inspect_text is not None:
            _inspect_text(raw)
        turns = json.loads(raw)
        if not valid_turns(turns) or len(turns) != row['turns']:
            raise BodyUnreadable('body-corrupt')
    except (ValueError, TypeError, zlib.error, UnicodeError, AttributeError, RecursionError):
        raise BodyUnreadable('body-corrupt') from None
    return row, turns


def original_path(settings, row):
    return Path(settings.originals_dir) / period_for(row['created_at']) / (row['key'].replace(':', '-') + '.tar.gz')


def conversation_rows(con, *, sid=None, prefix=False):
    sql = "SELECT * FROM sessions WHERE NOT (backend='claude' AND instr(id,'/agent-')>0)"
    params = ()
    if sid is not None:
        if prefix:
            sql += ' AND substr(id,1,?)=?'
            params = (len(sid), sid)
        elif ':' in sid:
            sql += ' AND key=?'
            params = (sid,)
        else:
            sql += ' AND id=?'
            params = (sid,)
    return con.execute(sql + ' ORDER BY key', params)


# @beacon[
#   id=opc-history@verified,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Verify stored body integrity, complete parse, whole native witness and current period image; missing Claude bytes are source-missing and all HTTP or transport failures are source-unreadable, never proof of deletion.,
# ]
def verified(key, *, con=None, settings=None, sources=None, exports=None, require_export=True):
    settings = oc_history_settings.load() if settings is None else settings
    owned = con is None
    if owned:
        con = open_archive(settings.archive_path, readonly=True)
    try:
        try:
            row, _ = stored_turns(con, key)
        except BodyUnreadable as error:
            return False, error.reason
        try:
            notes = json.loads(row['notes_json'] or '{}')
            if notes.get('unparsable_lines', 0):
                return False, 'body-incomplete'
        except (ValueError, TypeError, AttributeError):
            return False, 'body-corrupt'
        sources = Sources() if sources is None else sources
        try:
            witness = sources.live_witness(row)
        except FileNotFoundError:
            return False, 'source-missing' if row['backend'] == 'claude' else 'source-unreadable'
        except Exception:
            return False, 'source-unreadable'
        if witness != row['witness']:
            return False, 'witness-changed'
        if require_export:
            reason, found = (ExportIndex(settings) if exports is None else exports).session(row)
            if found != (row['witness'], row['body_sha256']):
                return False, reason
        return True, 'ok'
    finally:
        if owned and con is not None:
            con.close()


def verify_archive(con, settings, *, sources=None, program=None, keys=None):
    sources = Sources() if sources is None else sources
    selected = list(keys) if keys is not None else [row['key'] for row in con.execute(
        'SELECT key FROM sessions' + (' WHERE program_core=?' if program is not None else ''),
        (program,) if program is not None else ())] if con is not None else []
    rows = []
    for key in selected:
        ok, reason = verified(key, con=con, settings=settings, sources=sources)
        rows.append({'key': key, 'ok': ok, 'reason': reason})
    return {'sessions': rows, 'reasons': dict(Counter(row['reason'] for row in rows)),
            'total': len(rows), 'metrics': vars(sources.metrics)}


class OriginalUnusable(ValueError):
    def __init__(self, kind, reason):
        self.kind, self.reason = kind, reason
        super().__init__(kind + ': ' + reason)


def _neon_read_original(manifest, members, mtimes, names, damaged, missing, version):
    """Decode only existing pre-cutover originals; never a live source or a new archive."""
    ident, key = manifest['id'], manifest['key']
    host_uuid = ident.removeprefix('agy-')
    if str(uuid.UUID(host_uuid)) != host_uuid:
        damaged('Antigravity id is not canonical')
    if version == 2:
        record = json.loads(members['agy-meta.json'])
    else:
        records = json.loads(members['agy-records.json'])
        events = json.loads(members['agy-events.json'])
        if not isinstance(records, list) or not isinstance(events, list):
            damaged('invalid legacy Neon records')
        candidates = [row['body'] for row in records if row.get('kind') == 'execution' and row.get('record_key') == '']
        if len(candidates) != 1:
            missing('one legacy execution record')
        record = candidates[0]
    if not isinstance(record, dict) or record.get('execution_id') != ident or record.get('host_uuid') != host_uuid:
        damaged('Neon execution identity mismatch')
    native = record.get('native_session_id')
    if native is not None and (not isinstance(native, str) or not native or '/' in native or '\\' in native or native in ('.', '..')):
        damaged('invalid native conversation id')
    metadata = {'agy-meta.json', 'neon-record.json', 'native-index.json',
                'agy-records.json', 'agy-events.json', 'agy-cut.json'}
    for name in names:
        parts = name.split('/')
        allowed = name in metadata or (
            len(parts) >= 3 and parts[:2] == ['run', host_uuid]) or (
            native is not None and len(parts) == 3 and parts[:2] == ['native', 'conversations']
            and parts[2] in {native + suffix for suffix in ('.db', '.db-wal', '.db-shm')}) or (
            native is not None and len(parts) >= 4 and parts[:3] == ['native', 'brain', native]) or (
            native is not None and parts == ['native', 'annotations', native + '.pbtxt'])
        if not allowed:
            damaged('invalid Neon member ' + name)
    if not isinstance(manifest.get('witnesses'), dict) or key not in manifest['witnesses']:
        missing('main witness')
    return {'manifest': manifest, 'members': members, 'mtimes': mtimes, 'record': record,
            'run_folder': any(name.startswith('run/') for name in names)}


# @beacon[
#   id=opc-history@read_original,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Decode existing full originals entirely before extraction: validate regular unique relative tar members, manifest identities, nullable unrecorded Claude cwd, optional Claude v1 runtime_channels FIFO metadata (unique non-overlapping run/<native>/ locators, no tar payload), and exact size and SHA-256 for Claude, OpenCode and legacy Neon archives; native-only Neon originals remain offline-readable with no restore route.,
# ]
def read_original(path):
    path = Path(path)

    def damaged(reason):
        raise OriginalUnusable('damaged', f'{path}: {reason}')

    def missing(reason):
        raise OriginalUnusable('missing', f'{path}: {reason}')

    try:
        members, mtimes = {}, {}
        with tarfile.open(path, 'r:gz') as source:
            for member in source:
                parts = member.name.split('/')
                if not member.isfile() or member.name in members or member.name.startswith('/') or any(
                    part in ('', '.', '..') for part in parts):
                    damaged('invalid, duplicate or non-regular member ' + member.name)
                members[member.name] = source.extractfile(member).read()
                mtimes[member.name] = member.mtime
        manifest = json.loads(members.get('manifest.json', b'null'))
        if not isinstance(manifest, dict) or manifest.get('format') != 'session-history-original':
            damaged('not a session-history-original')
        backend, ident, key, version = (manifest.get(name) for name in ('backend', 'id', 'key', 'format_version'))
        native_only = backend in ('antigravity-native', 'antigravity-aside')
        if backend not in ('claude', 'opencode', 'antigravity', 'antigravity-native', 'antigravity-aside'):
            damaged('unknown manifest backend')
        if type(version) is not int or version not in (1, 2) or version == 2 and backend != 'antigravity':
            damaged('unsupported original version')
        if not isinstance(ident, str) or ident in ('', '.', '..') or '/' in ident or key != backend + ':' + ident:
            damaged('key, backend and id disagree')
        if not native_only and path.name != key.replace(':', '-') + '.tar.gz':
            damaged('filename and manifest disagree')
        # These prefixes validate the named manifest backend, never choose an engine.
        if (backend == 'claude' and not ident.startswith('cc-') or
            backend == 'opencode' and not ident.startswith('ses_') or
            backend == 'antigravity' and not ident.startswith('agy-')):
            damaged('id does not match its declared backend')
        files = manifest['files']
        if not isinstance(files, list) or any(not isinstance(row, dict) for row in files):
            damaged('invalid files manifest')
        names = [row['name'] for row in files]
        if len(set(names)) != len(names) or 'manifest.json' in names or set(members) != set(names) | {'manifest.json'}:
            damaged('member set differs from manifest')
        for row in files:
            data = members[row['name']]
            if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
                damaged('size or SHA-256 mismatch: ' + row['name'])
        if backend != 'claude' and 'runtime_channels' in manifest:
            damaged('runtime_channels is supported only for Claude originals')
        if native_only:
            if str(uuid.UUID(ident)) != ident:
                damaged('native id is not canonical')
            for name in names:
                parts = name.split('/')
                allowed = (backend == 'antigravity-aside' and len(parts) >= 5 and parts[0] == 'aside' and parts[2] == ident) or (
                    backend == 'antigravity-native' and (name == 'native-index.json'
                    or parts == ['native', 'annotations', ident + '.pbtxt']
                    or len(parts) == 3 and parts[:2] == ['native', 'conversations']
                    and parts[2] in {ident + suffix for suffix in ('.db', '.db-wal', '.db-shm')}
                    or len(parts) >= 4 and parts[:3] == ['native', 'brain', ident]))
                if not allowed:
                    damaged('invalid native member ' + name)
            return {'manifest': manifest, 'members': members, 'mtimes': mtimes}
        if backend == 'antigravity':
            return _neon_read_original(manifest, members, mtimes, names, damaged, missing, version)
        if backend == 'opencode':
            if set(names) != {'session.json', 'messages.json'}:
                damaged('OpenCode needs session.json and messages.json')
            info, messages = json.loads(members['session.json']), json.loads(members['messages.json'])
            if not isinstance(info, dict) or info.get('id') != ident:
                missing('matching session id')
            if not isinstance(info.get('location'), dict) or not info['location'].get('directory'):
                missing('session location directory')
            if not isinstance(messages, list) or any(not isinstance(item, dict) or not item.get('id') or not item.get('type')
                                                      for item in messages):
                missing('message ids and types')
            return {'manifest': manifest, 'members': members, 'mtimes': mtimes, 'info': info, 'messages': messages}
        native, transcripts = ident.removeprefix('cc-'), {}
        for name in names:
            parts = name.split('/')
            if not (name == 'host-record.json' or len(parts) >= 3 and parts[:2] == ['run', native] or
                    len(parts) >= 3 and parts[0] == 'projects' and (
                        len(parts) == 3 and parts[2] == native + '.jsonl' or len(parts) >= 4 and parts[2] == native)):
                damaged('invalid Claude member ' + name)
        record = json.loads(members['host-record.json'])
        if (
            not isinstance(record, dict)
            or any(record.get(name) is None for name in ('native_uuid', 'execution_id', 'generation'))
            or 'cwd' not in record
            or (record['cwd'] is not None and not isinstance(record['cwd'], str))
        ):
            missing('Claude historical byte locator')
        if record['native_uuid'] != native or record['execution_id'] != ident:
            damaged('Claude record identity mismatch')
        witnesses = manifest['witnesses']
        if not isinstance(witnesses, dict) or key not in witnesses:
            missing('main witness')
        for witness_key, witness in witnesses.items():
            if witness_key != key and not witness_key.startswith(key + '/agent-'):
                damaged('witness belongs to another conversation')
            if witness.get('kind') == 'claude-transcript':
                suffix = native + '.jsonl' if witness_key == key else native + '/subagents/' + witness_key.split('/')[-1] + '.jsonl'
                matches = [name for name in names if name.startswith('projects/') and '/'.join(name.split('/')[2:]) == suffix]
                if len(matches) != 1:
                    missing('transcript for ' + witness_key)
                transcripts[matches[0]] = witness
        runtime_channels = []
        if 'runtime_channels' in manifest:
            raw_channels = manifest['runtime_channels']
            if not isinstance(raw_channels, list):
                damaged('invalid runtime_channels manifest')
            file_names = set(names)
            file_paths = {row['path'] for row in files if isinstance(row.get('path'), str)}
            file_norm_paths = {os.path.normpath(p) for p in file_paths}
            seen_chan_names = set()
            seen_chan_paths = set()
            seen_chan_norm_paths = set()
            for entry in raw_channels:
                if not isinstance(entry, dict) or set(entry.keys()) != {'name', 'path', 'kind', 'dev', 'ino'}:
                    damaged('invalid runtime channel entry')
                cname = entry['name']
                cpath = entry['path']
                ckind = entry['kind']
                cdev = entry['dev']
                cino = entry['ino']
                if ckind != 'fifo':
                    damaged('unsupported runtime channel kind: ' + repr(ckind))
                if not isinstance(cname, str) or cname.startswith('/'):
                    damaged('invalid runtime channel name')
                cparts = cname.split('/')
                if any(part in ('', '.', '..') for part in cparts) or len(cparts) < 3 or cparts[:2] != ['run', native]:
                    damaged('invalid Claude runtime channel name ' + cname)
                if cname in seen_chan_names or cname in file_names or cname == 'manifest.json' or cname in members:
                    damaged('duplicate or overlapping runtime channel name ' + cname)
                if (
                    not isinstance(cpath, str)
                    or not cpath.startswith('/')
                    or '\x00' in cpath
                    or any(part in ('.', '..') for part in cpath.split('/'))
                ):
                    damaged('invalid runtime channel path')
                cpath_norm = os.path.normpath(cpath)
                if (
                    cpath in seen_chan_paths
                    or cpath_norm in seen_chan_norm_paths
                    or cpath in file_paths
                    or cpath_norm in file_norm_paths
                ):
                    damaged('duplicate or overlapping runtime channel path ' + cpath)
                if type(cdev) is not int or cdev < 0 or type(cino) is not int or cino <= 0:
                    damaged('invalid runtime channel device or inode')
                seen_chan_names.add(cname)
                seen_chan_paths.add(cpath)
                seen_chan_norm_paths.add(cpath_norm)
                runtime_channels.append({
                    'name': cname,
                    'path': cpath,
                    'kind': ckind,
                    'dev': cdev,
                    'ino': cino,
                })
        run_folder = any(name.startswith('run/' + native + '/') for name in names)
        if run_folder and record.get('run_dir'):
            prompt = 'run/' + native + '/' + Path(record['run_dir']).name + '/prompt.md'
            if prompt not in members:
                missing(prompt)
        return {'manifest': manifest, 'members': members, 'mtimes': mtimes,
                'record': record, 'transcripts': transcripts, 'run_folder': run_folder,
                'runtime_channels': runtime_channels}
    except OriginalUnusable:
        raise
    except (OSError, EOFError, tarfile.TarError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        damaged(str(error))


def _restore_key(key, con=None):
    """Canonical archive key or exact stored native id; no engine-prefix routing."""
    if ':' in key:
        backend, ident = key.split(':', 1)
        if backend not in ('claude', 'opencode', 'antigravity', 'antigravity-native') or not ident:
            raise ValueError('KEY must name a canonical archive key or an exact stored id')
        canonical = key
    elif con is not None:
        rows = list(con.execute('SELECT key FROM sessions WHERE id=?', (key,)))
        if len(rows) != 1:
            raise ValueError('native id does not identify exactly one archived conversation')
        canonical = rows[0]['key']
    else:
        raise ValueError('a native id requires the archive lookup')
    if con is not None:
        row = con.execute('SELECT backend,parent_key FROM sessions WHERE key=?', (canonical,)).fetchone()
        if row is not None and row['backend'] == 'claude' and row['parent_key'] is not None:
            return row['parent_key']
    return canonical


def print_trim_plan(plan, *, dry_run=True):
    print('Read-only trim plan; no conversation is deleted.')
    for row in plan.get('sessions', ()):
        print(row['key'] + ': ' + ('eligible' if row['eligible'] else row['reason']))
    for failure in plan.get('failures', ()):
        print('Source unavailable: ' + compact(failure))


def _print_restore(result):
    for item in result['conversations']:
        print(item['outcome'] + ' ' + item['key'] + ': ' + item.get('detail', ''))
    print(compact(result))


# @beacon[
#   id=opc-history@rebuild,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Rebuild only from fully validated period images, preserving exact native bodies, optional facts and archival-legacy turn rows; nullable clocks and unknown periods survive, and failed temporary rebuilds are removed deterministically.,
# ]
def rebuild(folder, target, *, replace=True):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix='.history-rebuild-', suffix='.sqlite3', dir=target.parent)
    os.close(fd)
    con, count = None, 0
    try:
        con = open_archive(temp)
        con.execute('BEGIN IMMEDIATE')
        for path in sorted(Path(folder).glob('session-history-*.jsonl.gz')):
            values = _read_period(path)
            count += 1
            _remember_export_periods(con, [values[0]['month']])
            accepted = set()
            for value in values[1:]:
                kind = value['type']
                if kind == 'unit':
                    previous = con.execute('SELECT archived_at FROM units WHERE unit_key=?', (value['unit_key'],)).fetchone()
                    if previous is None or previous[0] < value['archived_at']:
                        _upsert(con, 'units', UNIT_COLUMNS, value)
                elif kind == 'session':
                    previous = con.execute('SELECT archived_at,pruned_at FROM sessions WHERE key=?', (value['key'],)).fetchone()
                    incoming = max(value['archived_at'], value.get('pruned_at') or 0)
                    if previous is not None and max(previous['archived_at'], previous['pruned_at'] or 0) >= incoming:
                        continue
                    row = _prepare_session_row(value, migration=True)
                    raw = compact(value['turns']).encode('utf-8')
                    row.update(turns=len(value['turns']), body_bytes=len(zlib.compress(raw, 6)))
                    _upsert(con, 'sessions', SESSION_COLUMNS, row)
                    _upsert(con, 'bodies', ('key', 'codec', 'body'),
                            {'key': row['key'], 'codec': 'zlib-json', 'body': zlib.compress(raw, 6)})
                    con.execute('DELETE FROM facts WHERE key=?', (row['key'],))
                    con.execute('DELETE FROM session_turns WHERE key=?', (row['key'],))
                    accepted.add(row['key'])
                elif value['key'] in accepted and kind == 'facts':
                    _upsert(con, 'facts', FACTS_COLUMNS, _facts_row(value['key'], value['facts']))
                elif value['key'] in accepted and kind == 'session_turns':
                    for row in value['rows']:
                        con.execute(f"INSERT OR REPLACE INTO session_turns ({','.join(TURN_COLUMNS)}) "
                                    f"VALUES ({','.join('?' for _ in TURN_COLUMNS)})",
                                    tuple(row[name] for name in TURN_COLUMNS))
        con.commit()
        counts = {table: con.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                  for table in ('sessions', 'units', 'bodies')}
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        con.close()
        con = None
        with open(temp, 'rb') as source:
            os.fsync(source.fileno())
        if replace:
            os.replace(temp, target)
        else:
            try:
                os.link(temp, target)
            except FileExistsError:
                return {'files': count, **counts, 'path': str(target), 'seeded': False}
        return {'files': count, **counts, 'path': str(target), 'bytes': target.stat().st_size}
    finally:
        if con is not None:
            con.close()
        for suffix in ('', '-wal', '-shm'):
            path = temp + suffix
            if os.path.exists(path):
                os.unlink(path)


# @beacon[
#   id=opc-history@seed_missing,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Before a writer creates a missing History database, rebuild its own validated backup images without replacing a concurrently created database; damaged images remain loud failures.,
# ]
def seed_missing(settings):
    if str(settings.archive_path) == ':memory:' or Path(settings.archive_path).exists():
        return None
    if not any(Path(settings.export_dir).glob('session-history-*.jsonl.gz')):
        return None
    return rebuild(settings.export_dir, settings.archive_path, replace=False)


# @beacon[
#   id=opc-history@status,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read History's own stored receipts and file sizes only; no source scan, inferred stale clock, host read or retired settings field is used.,
# ]
def status(settings):
    con = open_archive(settings.archive_path, readonly=True)
    try:
        capture_record = meta_get(con, 'last_capture')
        return {'status': 'complete' if con is not None else 'empty',
                'capture_state': json.loads(capture_record)['state'] if capture_record is not None else 'never',
                'last_capture_at': meta_get(con, 'last_capture_at'), 'last_capture': capture_record,
                'last_sweep_at': meta_get(con, 'last_sweep_at'), 'last_sweep': meta_get(con, 'last_sweep'),
                'last_export_at': meta_get(con, 'last_export_at'), 'settings': vars(settings),
                'archive_path': settings.archive_path,
                'sessions': con.execute('SELECT count(*) FROM sessions').fetchone()[0] if con is not None else 0,
                'units': con.execute('SELECT count(*) FROM units').fetchone()[0] if con is not None else 0}
    finally:
        if con is not None:
            con.close()


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    verbs = cli.add_subparsers(dest='verb', required=True)
    for verb in ('archive', 'verify'):
        command = verbs.add_parser(verb)
        command.add_argument('--program')
        command.add_argument('--session', nargs='+', dest='sessions')
        command.add_argument('--all', action='store_true')
        if verb == 'archive':
            command.add_argument('--dry-run', action='store_true')
    export = verbs.add_parser('export')
    export.add_argument('--all', action='store_true')
    export.add_argument('--month')
    rebuild_cli = verbs.add_parser('rebuild')
    rebuild_cli.add_argument('--from-exports', required=True)
    rebuild_cli.add_argument('--to', required=True)
    restore = verbs.add_parser('restore')
    restore.add_argument('key')
    for name in ('capture', 'sweep', 'status', 'migrate'):
        verbs.add_parser(name)
    install = verbs.add_parser('install-capture')
    install.add_argument('--dry-run', action='store_true')
    prune = verbs.add_parser('prune')
    prune.add_argument('--dry-run', action='store_true')
    prune.add_argument('--key')
    purge = verbs.add_parser('purge')
    purge.add_argument('--key')
    purge.add_argument('--batch')
    purge.add_argument('--replan', action='store_true')
    purge.add_argument('--list', nargs='?', const=True, default=False)
    purge.add_argument('--foreign', action='store_true')
    purge.add_argument('--engine')
    purge.add_argument('--path', action='append', nargs='+')
    purge.add_argument('--transcript-path')
    purge.add_argument('--no-transcript', action='store_true')
    purge.add_argument('--apply', action='store_true')
    facts = verbs.add_parser('facts')
    facts.add_argument('--backfill', action='store_true', required=True)
    facts.add_argument('--limit', type=int)
    compact_cli = verbs.add_parser('compact-month')
    compact_cli.add_argument('month', nargs='?')
    compact_cli.add_argument('--month', dest='month_flag')
    clear_mail = verbs.add_parser('clear-unauthored-mail-turns')
    clear_mail_mode = clear_mail.add_mutually_exclusive_group()
    clear_mail_mode.add_argument('--dry-run', action='store_true')
    clear_mail_mode.add_argument('--apply', action='store_true')
    return cli


# @beacon[
#   id=opc-history@main,
#   slice_labels=opc-history,opc-trim,
#   kind=ast,
#   comment=Dispatch History verbs including clear-unauthored-mail-turns (dry-run read-only by default, --apply writes under History locks); keyed purge previews the F2 owner's read-only assessment with the same path/transcript/waiver options as apply. Apply retains caller attestation and the transactional recheck; unkeyed prune keeps its existing inventory planner.,
# ]
def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.verb == 'install-capture':
            return history_capture_units.install_capture_units(dry_run=args.dry_run)
        settings = oc_history_settings.load()
        if args.verb == 'prune':
            import history_trim
            if args.key is not None:
                result = history_trim.trim_one(
                    args.key, settings=settings, dry_run=args.dry_run, require_caller=not args.dry_run)
            else:
                result = history_trim.run(
                    settings=settings, dry_run=args.dry_run, require_caller=not args.dry_run)
            print(compact(result))
            return int(bool(result.get('failures')) or (not args.dry_run and bool(result.get('skipped'))))
        if args.verb == 'purge':
            import history_trim
            flat_paths = [p for group in (args.path or ()) for p in group] or None
            if args.foreign and args.list:
                eng = args.list if isinstance(args.list, str) else args.engine
                if not eng:
                    raise ValueError('purge --foreign --list requires an engine (claude|opencode|antigravity)')
                result = history_trim.list_foreign(eng)
                print(compact(result))
                return 0
            if args.list:
                result = history_trim.list_purges()
                print(compact(result))
                return 0
            if args.replan:
                if not args.key:
                    raise ValueError('purge --replan requires --key <target>')
                result = history_trim.replan_purge(args.key, settings=settings, require_caller=True)
                print(compact(result))
                return 0 if result.get('ok') else 1
            if args.batch:
                if not args.apply:
                    raise ValueError('purge --batch requires --apply')
                result = history_trim.purge_batch(
                    args.batch,
                    settings=settings,
                    paths=flat_paths,
                    transcript_path=args.transcript_path,
                    no_transcript=args.no_transcript,
                    require_caller=True,
                )
                print(compact(result))
                return 0 if result.get('ok') else 1
            if args.key:
                if args.apply:
                    result = history_trim.purge_one(
                        args.key,
                        settings=settings,
                        paths=flat_paths,
                        transcript_path=args.transcript_path,
                        no_transcript=args.no_transcript,
                        require_caller=True,
                    )
                    print(compact(result))
                    return 0 if result.get('ok') else 1
                result = history_trim.assess_purge(
                    args.key, settings=settings, paths=flat_paths,
                    transcript_path=args.transcript_path, no_transcript=args.no_transcript,
                )
                print(compact(result))
                return int(bool(result.get('failures')))
            result = history_trim.list_purges()
            print(compact(result))
            return 0
        if args.verb == 'status':
            print(compact({**status(settings), 'capture_timer': history_capture_units.timer_status()}))
            return 0
        if args.verb == 'restore':
            import history_trim
            result = history_trim.restore_purged(args.key, settings=settings, require_caller=True)
            _print_restore(result)
            return int(bool(result['exports']['failures']) or any(
                item['outcome'] not in ('restored', 'already-restored') for item in result['conversations']))
        if args.verb == 'rebuild':
            print(compact(rebuild(args.from_exports, args.to)))
            return 0
        readonly = (
            args.verb == 'verify'
            or (args.verb == 'archive' and args.dry_run)
            or (args.verb == 'clear-unauthored-mail-turns' and not args.apply)
        )
        attested_actor = None
        if args.verb == 'capture' or (args.verb == 'archive' and not args.dry_run):
            attested_actor = attest_history_caller('oc-history-capture', 'history_capture')
        elif args.verb == 'sweep':
            attested_actor = attest_history_caller('oc-history-sweep', 'purge_sweep')
        if not readonly:
            seed_missing(settings)
        con = open_archive(settings.archive_path, readonly=readonly)
        if con is None and args.verb == 'archive':
            con = open_archive(':memory:')
        try:
            if args.verb == 'migrate':
                result = {'schema_version': SCHEMA_VERSION, 'archive_path': settings.archive_path}
            elif args.verb == 'capture':
                result = capture(con, settings, recorded_by=attested_actor)
                print(compact(capture_summary(result)))
                return int(bool(result['failed'] or result['unresolved']))
            elif args.verb == 'sweep':
                result = sweep(
                    con,
                    settings,
                    recorded_by=attested_actor,
                    blocking=(attested_actor == 'job:oc-history-sweep'),
                )
                print(compact(sweep_summary(result)))
                return int(bool(
                    result['failed']
                    or result['unresolved']
                    or result['exports']['failures']
                    or result.get('purge', {}).get('failures')
                ))
            elif args.verb == 'export':
                result = export_archive(con, settings, month=args.month)
            elif args.verb == 'facts':
                result = backfill_facts(con, settings, limit=args.limit)
                result['exports'] = export_archive(con, settings)
            elif args.verb == 'compact-month':
                target_month = args.month_flag or args.month
                if not target_month:
                    raise ValueError('compact-month requires a YYYY-MM (or unknown) month argument')
                result = compact_month(target_month, con=con, settings=settings, require_caller=True)
                print(compact(result))
                return 0 if result['ok'] else 1
            elif args.verb == 'clear-unauthored-mail-turns':
                result = clear_unauthored_mail_turns(con, settings, apply=args.apply)
            else:
                program = _program_core(args.program) if args.program is not None else None
                if args.verb == 'verify':
                    result = verify_archive(con, settings, program=program, keys=args.sessions)
                    print(compact(result))
                    return int(any(not item['ok'] for item in result['sessions']))
                with (nullcontext() if args.dry_run else history_lock(settings, 'archive', blocking=False)):
                    result = archive(
                        con,
                        Selection(
                            program=program,
                            sessions=set(args.sessions) if args.sessions is not None else None,
                            all=args.all,
                            dry_run=args.dry_run,
                        ),
                        settings=settings,
                        recorded_by=attested_actor,
                        _lock_held=not args.dry_run,
                    )
                    if not args.dry_run:
                        result['exports'] = export_archive(con, settings)
            print(compact(result))
            return int(bool(result.get('failed') or result.get('failures') or result.get('facts_error')
                            or result.get('exports', {}).get('failures')))
        finally:
            if con is not None:
                con.close()
    except (HistoryBusy, OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        print('oc.sh history: ' + str(error), file=sys.stderr)
        return 1
    except Exception as error:
        if type(error).__name__ in ('StateRefused', 'IdentityRefused', 'StoreError'):
            print('oc.sh history: ' + str(error), file=sys.stderr)
            return 1
        raise


if __name__ == '__main__':
    raise SystemExit(main())
