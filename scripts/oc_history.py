#!/usr/bin/env python3
"""Permanent, reduced Claude/OpenCode history. Run through ``oc.sh history``.

Archiving sources are read-only; the explicit prune executor alone removes
verified live copies. This module alone writes the history archive; the pane
does not import it. A session, its body and its unit are committed together.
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
import zlib

# The archiver's only persistent outputs are its configured data/logs, not
# import caches beside source files (also when launched outside the test env).
sys.dont_write_bytecode = True

import history_capture_units
import oc_client
import oc_history_settings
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
SCHEMA_VERSION, ARCHIVE_VERSION = 2, 3
NOTICE_LABEL = 1000                              # characters of an OpenCode notice History keeps: its wake label
SESSION_TYPES = (
    ('key', 'TEXT PRIMARY KEY NOT NULL'), ('unit_key', 'TEXT NOT NULL'),
    ('backend', 'TEXT NOT NULL'), ('id', 'TEXT NOT NULL'), ('native_uuid', 'TEXT'),
    ('program_core', 'TEXT'), ('parent_key', 'TEXT'), ('kind', 'TEXT NOT NULL'),
    ('role', 'TEXT'), ('title', 'TEXT'), ('chosen_name', 'TEXT'), ('socket', 'TEXT'),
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
)
SESSION_COLUMNS = tuple(name for name, _ in SESSION_TYPES)
UNIT_COLUMNS = ('unit_key', 'kind', 'program_core', 'first_at', 'last_at', 'sessions',
                'cost_usd', 'backends_json', 'sealed_at', 'seal', 'telemetry_json', 'archived_at')
DDL = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions ({','.join(n + ' ' + t for n, t in SESSION_TYPES)},
    UNIQUE(backend,id));
CREATE INDEX IF NOT EXISTS sessions_unit_last ON sessions(unit_key,last_at);
CREATE INDEX IF NOT EXISTS sessions_program ON sessions(program_core);
CREATE INDEX IF NOT EXISTS sessions_last ON sessions(last_at);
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


def open_archive(path, *, readonly=False):
    """Open/migrate the writer schema, or read an existing archive without migration (absent = None).

    Read-only connections let SQLite map existing main-file pages on demand, avoiding a filesystem
    read per page on mounted drives. SQLite still reads committed WAL pages and owns snapshot isolation;
    this is a per-connection access path, not immutable mode, a body cache or a persistent setting.
    """
    path = Path(path) if str(path) != ':memory:' else ':memory:'
    if readonly:
        if not path.exists():
            return None
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, isolation_level=None)
        con.execute('PRAGMA mmap_size=268435456')
    else:
        if path != ':memory:':
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(path.parent, 0o700)
        con = sqlite3.connect(str(path), isolation_level=None, timeout=10)
        con.execute('PRAGMA busy_timeout=10000')
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=FULL')
        con.execute('PRAGMA foreign_keys=ON')
        try:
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
#   comment=Shared History and memory reducer reads every stored Neon events page of 200 rows then every inputs page (oc_agy.pages) and one receipt per automation-stamped input before comparing the archive witness; retains exact committed-prefix identities clocks and synthetic attribution without live state observation or native wake.,
# ]
def reduce_antigravity(call, execution_id, *, record=None, page_size=200):
    """Reduce stored host pages, never parse native transcripts or reinterpret native row types."""
    record = record or {}
    reduced = Reduced(cwd=record.get('cwd'), created_at=stamp_ms(record.get('first_launched_at')),
                      last_at=stamp_ms(record.get('recency') or record.get('last_input_at') or
                                       record.get('updated_at') or record.get('first_launched_at')))
    first, rows, offset = None, [], 0
    while True:
        page = call('antigravity', operation='events', execution_id=execution_id,
                    offset=offset, limit=page_size)
        if page is None:
            raise FileNotFoundError(execution_id)
        if first is None:
            first = page
        if page.get('execution_id') != execution_id or page.get('epoch') != first.get('epoch'):
            raise ValueError('native stored conversation changed identity during capture')
        remaining = first['total'] - len(rows)
        part = page['rows'][:remaining]
        rows.extend(part)
        if len(rows) >= first['total']:
            break
        if not part or page.get('next_offset') is None:
            raise ValueError('native stored conversation prefix is incomplete')
        offset = page['next_offset']
    automated = set()
    import oc_agy
    for inputs in oc_agy.pages(lambda **cursor: call('antigravity', operation='inputs', execution_id=execution_id,
                                                     **cursor)):
        for item in inputs.get('inputs', []):
            stamp = item.get('stamp') or {}
            if stamp.get('sender_kind') in ('script', 'engine', 'desk', 'inbox', 'allocator',
                                            'worker', 'helper', 'conductor', 'seat'):
                receipt = call('antigravity', operation='receipt', execution_id=execution_id, message_uuid=item['id'])
                if receipt and receipt.get('consumed') and type(receipt.get('consumption_step')) is int:
                    automated.add((receipt['generation'], receipt['consumption_step']))
    for row in rows:
        if row.get('kind') not in ('user', 'assistant') or row.get('isMeta'):
            continue
        text = row.get('text') or ''
        if not text:
            continue
        ts = stamp_ms(row.get('time'))
        value = turn(row['kind'], ts, text, row['uuid'])
        if row['kind'] == 'user' and (row.get('generation'), row.get('step_index')) in automated:
            value['origin'] = 'synthetic'
        if row['kind'] == 'assistant' and row.get('model'):
            value['model'] = row['model']
        add_turn(reduced, value)
        reduced.raw_bytes += row.get('textBytes') or len(text.encode('utf-8'))
        if ts is not None:
            reduced.created_at = min(reduced.created_at, ts) if reduced.created_at is not None else ts
            reduced.last_at = max(reduced.last_at, ts) if reduced.last_at is not None else ts
    reduced.facts = {'status': 'complete', 'source': 'committed native conversation rows'}
    reduced.witness = compact({
        'kind': 'antigravity-native', 'store': first['store'], 'epoch': first['epoch'],
        'execution': execution_id, 'generation': first['generation'], 'rows': len(rows),
        'automation': sorted(automated),
        'sha256': hashlib.sha256(compact([rows, sorted(automated)], sort_keys=True).encode('utf-8')).hexdigest(),
    }, sort_keys=True)
    return reduced


# @beacon[
#   id=opc-history@antigravity_session,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Project one stored Neon execution into its permanent History identity and program or parent links, preserving native clocks and source metadata for archival capture and live Manager memory.,
# ]
def antigravity_session(record):
    """One shared stored execution-to-session projection for History and live Manager memory."""
    from claude_live import host_row_fields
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
TRIM_LABEL_KEYS = ('program_core', 'title', 'seat_base', 'pre_pass', 'registry_n')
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
#   comment=History's own remembered copy of every host session (tombstones included) cut to the keys the trim rules read (trim_record), with the store's token and the card version it is current through, in a derived, droppable file beside the archive. read asks the host's changes question from that version (never wait), folds the changed rows in with one compare-and-set write and answers every row: the set a whole-inventory list(all=True) gave, at the cost of what changed. Another store token or none, a version below the remembered one, a changed key list, or the old host's way (K0's fallback: version None, a full resync) starts again from the beginning; two stores' versions never mix.,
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
    #   slice_labels=opc-history,opc-host-callers,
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
    #   slice_labels=opc-host-callers,opc-history,
    #   kind=ast,
    #   comment=History native census uses stored select for one role (every page, oc_agy.pages) or drains changes pages of 200 from version zero into memory on each archive run (every capture and sweep and seal) and on each full trim plan; no retained Neon cursor and no ceiling on the walk; no live state observation and no native process wake.,
    # ]
    def antigravity_list(self, role=None):
        """List committed execution cards, optionally by typed role; drain the existing changes pages."""
        if role is not None:
            import oc_agy
            rows = []
            for page in oc_agy.pages(lambda **cursor: self._antigravity_call(
                    'antigravity', operation='select', by='role', value=role, **cursor)):
                rows.extend(page['rows'])
            return rows
        rows, since = {}, 0
        while True:
            page = self._antigravity_call('antigravity', operation='changes', since=since, limit=200)
            rows.update((row['execution_id'], row) for row in page['rows'])
            if not page.get('has_more'):
                return list(rows.values())
            since = page['version']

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


class Telemetry:
    """The pane's own answers, with one lazy Inventory and per-run unit memo (no TTL)."""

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
#   comment=The compact copy's telemetry rows for one session, through the ledger's own reader (usage_db_turns): the launch stamp, every turn with its send kind, sender, leg and absorption, and every tool call with its whole input, clocks, background run and completion notice, tt0.4 class, what a wait waits on, edited paths and exit, in epoch ms. None when unreadable: the body is archived regardless and trimming never waits on it.,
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
#   id=opc-history@programs_for_opencode,
#   slice_labels=opc-history,opc-engine,
#   kind=ast,
#   comment=Which program each session of one OpenCode read belongs to, for History's archive attribution, its seal census (source_programs) and its trim plan (spec VXED27 §5 M8): Meta's one ownership ladder (engine.meta.rules.RunningOwners: launch stamp, parent links, title flagged) judged over the whole read, never a rule of History's own; a six-character core or None, with the ladder's problem when it could not settle the owner (unclear: the trim holds it, never judges it as of no program). opencode_row stays only for the display fields History stores (kind, socket, Manager session, folder, the Manager flag). Sessions no longer live keep the program History archived them under (Meta's History adapter).,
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
    prefixes in the same epoch compare by row count and generation.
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
#   id=opc-history@write_session,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The one session writer: take its publication lock without waiting so trimming defers only this key; preserve restored_at and commit row/body/compact-copy facts/unit together after rereading the stored row. Trimmed rows, transcript-to-record downgrades, older overlapping captures and equal witnesses write nothing.,
# ]
def write_session(con, row, reduced, *, ledger, unit_telemetry, settings=None):
    """Publish one capture atomically, or raise HistoryBusy for this key only."""
    body = compact(reduced.turns).encode('utf-8')
    compressed = zlib.compress(body, 6)
    row.update(first_at=next((t['ts'] for t in reduced.turns if t['ts'] is not None), None),
               cost_usd=reduced.cost, tokens_json=compact(reduced.tokens) if reduced.tokens is not None else None,
               models_json=compact(list(dict.fromkeys(t['model'] for t in reduced.turns if 'model' in t))),
               levels_json=compact(list(dict.fromkeys(t['effort'] for t in reduced.turns if 'effort' in t))),
               turns=len(reduced.turns), turn_facts_json=compact(reduced.facts), notes_json=compact(reduced.notes),
               raw_bytes=reduced.raw_bytes, witness=reduced.witness, body_sha256=hashlib.sha256(body).hexdigest(),
               body_bytes=len(compressed), archive_version=ARCHIVE_VERSION)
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


# @beacon[
#   id=opc-history@archive,
#   slice_labels=opc-history,opc-host-callers,
#   kind=ast,
#   comment=Capture sweep seal and explicit archive runs census Claude OpenCode and Neon through existing source readers; every selected Neon conversation is fully reduced before witness equality or the shared idle cutoff is checked. Publish per-session bodies and units without replacing newer captures and defer publication-locked keys without waiting.,
# ]
def archive(con, selection, *, sources=None, telemetry=None, settings=None):
    """Archive selected Claude, OpenCode and committed Neon sources; defer only publication-locked keys."""
    settings = settings or oc_history_settings.load()
    sources = sources or Sources()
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
    from claude_launch import SessionNames
    names = SessionNames().all()  # read only; never set/forget
    from claude_live import host_row_fields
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
            try:
                reduced = sources.antigravity_reduce(record)
                row['created_at'] = reduced.created_at if reduced.created_at is not None else row['created_at']
                row['last_at'] = reduced.last_at if reduced.last_at is not None else row['last_at']
                row['unit_key'] = unit_key(key, core, parents, cores)
                row['chosen_name'] = names.get(row['native_uuid']) or row.get('chosen_name')
                save(row, reduced)
            except Exception as error:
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
#   comment=The one-time seals --backfill path: discovered/archive cores without a ledger line, root registry then oc_sessions.seal_created_ms; reopened roots stay unsealed and zero creation time uses logged last activity. Source-census failures from the archive run or this census keep the completion marker pending; complete reads alone close it. The existing ledger module writes the index; Workflowy is read only.,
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
        from oc_common import Workflowy, registry_from_note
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
                        iface, _registry = registry_from_note(note)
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
#   comment=The daily timer's sweep archives and exports before the one automatic trim executor; its first Keep run starts keep_rule_since and sends one dated plan through the Manager on duty. Maintenance excludes other sweeps but not captures; each conversation's publication locks are released before the next action. Persist last_sweep_at and last_trim_at with counts and publish trim-status.json atomically for the census; remove day-old hidden original temps.,
# ]
def sweep(con, settings=None, *, sources=None, telemetry=None, workflowy_factory=None, host=None, pins=None):
    """Archive/publish, then trim by Keep on the daily timer, independently of the App.

    The maintenance lock admits only one sweep or real prune. Capture has its
    own admission and each trim action releases its publication locks before
    the next conversation, so capture continues throughout a long first trim.
    """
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
            if halted:
                result['trim_skipped'] = halted
            elif settings.trim_enabled:
                result['trim'] = prune(con, settings, sources=sources, host=host, pins=pins,
                                       workflowy_factory=workflowy_factory, print_report=False, automatic=True)
                if meta_get(con, 'keep_rule_card_at') is None:
                    try:
                        delivered = _send_keep_plan(result['trim']['plan'])
                        if delivered:
                            meta_set(con, 'keep_rule_card_at', now_ms())
                        else:
                            raise RuntimeError('the first Keep plan has not reached the Manager on duty')
                    except Exception as error:
                        result.setdefault('failures', []).append({'source': 'keep plan', 'reason': str(error)})
                        result['failed'] += 1
                        history_log('first Keep plan: ' + str(error), settings)
            result['duration_seconds'] = time.perf_counter() - start
            con.execute('BEGIN IMMEDIATE')
            try:
                at = now_ms()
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


def _send_keep_plan(plan):
    """One notice through the archive notice's existing Manager delivery path, never an item."""
    import oc_archive_schedule
    import oc_managers
    import oc_steer

    text = io.StringIO()
    with redirect_stdout(text):
        print('History keeps a sealed program live while it has Keep or a program ★; new programs are no longer starred automatically.')
        print('Please put this first dated plan to Dan. No conversation leaves before its eligibility date.')
        print_trim_plan(plan)
    delivered = False

    async def send():
        nonlocal delivered
        who = {'kind': 'session', 'label': 'History Keep plan'}
        state = oc_archive_schedule.local_duty(await oc_managers.manager_state(who=who, env={}))
        args = oc_steer.build_parser().parse_args(['--manager', '--asks', '--file', '-'])
        args.live_recipient_only = True
        args.archive_notice = True

        def admitted(receipt):
            nonlocal delivered
            delivered = True

        args.on_delivered = admitted
        with redirect_stdout(sys.stderr):
            await oc_steer.run_manager(args, text.getvalue(), args.manager, who=who, state=state)

    asyncio.run(send())
    return delivered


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
#   comment=The 15-minute capture under independent admission: archive every changed conversation, open ones included, while maintenance runs. A publication-locked key alone is deferred without waiting; its next capture retries. No seals/exports/trim or last_sweep_at. Torn final lines skip once then fail if unchanged or torn an hour; confirmed owner deletions are gone, source failures fail. Persist capture metadata and bounded deferred counts.,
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
#   comment=One atomic month/year export writer from one read transaction: missing or stale whole-period images (a period backfill_facts marked stale included) include source-clock relocations and remembered periods now empty; each session's compact-copy facts follow it as a facts line. Header counts detect departures as well as through advances; gzip to same-folder temp then fsync/replace heals interrupted and overlapping publications. A conversation in the image being replaced that the archive has never seen (no row at all) is carried over verbatim with its unit, never dropped; the header counts it as carried.,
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
                    if value.get('type') in ('session', 'facts') and value.get('key') not in known:
                        # a never-seen session's compact copy travels right after it, as it was written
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
            if old and old['through'] >= period['through'] and (
                    old.get('sessions'), old.get('units')) == (period['sessions'], period['units']) and label not in stale:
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
                          **({'carried': sum(1 for line in carried if line.startswith('{"type":"session"'))}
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
                            # L-07: the decoded body is called turns; its row count is recovered by len on rebuild.
                            row['turns'] = turns
                            emit({'type': 'session', **row})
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
#   comment=The exact §3.4 body shape, V1 to V3 alike (not a second reducer): dense ordered turns and tool stubs; V2 adds an optional native `id` right after a turn's text and after a stub's child; V3 adds the user origins queued steer relay synthetic and an optional last key `end` (an OpenCode turn's end-of-turn outcome). Used by verified (trim rule R7) and rebuild, so a V3 body is never body-corrupt and V1 and V2 bodies stay valid.,
# ]
def valid_turns(turns):
    """The §3.4 shape of V1-V3 bodies, not a second reducer: dense ordered turns and tool entries (V2: optional ids;
    V3: the mid-turn and notice origins, and `end`)."""
    if not isinstance(turns, list):
        return False
    for seq, value in enumerate(turns):
        if not isinstance(value, dict) or list(value)[:4] != ['seq', 'role', 'ts', 'text']:
            return False
        if type(value['seq']) is not int or value['seq'] != seq or value['role'] not in ('user', 'assistant'):
            return False
        if value['ts'] is not None and type(value['ts']) is not int or not isinstance(value['text'], str):
            return False
        optional = ('id', 'tools', 'model', 'effort', 'end') if value['role'] == 'assistant' else ('id', 'origin', 'end')
        if list(value)[4:] != [key for key in optional if key in value]:
            return False
        if 'id' in value and not native_id(value['id']):
            return False
        if 'origin' in value and value['origin'] not in (
                'task-notification', 'interrupt', 'shell', 'queued', 'steer', 'relay', 'synthetic'):
            return False
        if 'end' in value and not (isinstance(value['end'], str) and value['end']):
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
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The ONE trim gate: stored_turns preserves V1 row/body/version/codec/hash/shape/count checks, then parse completeness, the freshly recomputed WHOLE live witness and current-grain backup witness/hash; fixed reasons and results remain unchanged.,
# ]
def verified(key, *, con=None, settings=None, sources=None, exports=None):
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


def _trim_descendants(rows, key):
    """Live removal geometry only, children first; no eligibility rule lives here."""
    children = {}
    for row in rows.values():
        children.setdefault(row.get('parent_key'), []).append(row['key'])
    order, seen = [], set()

    def visit(current):
        if current in seen:
            return
        seen.add(current)
        for child in sorted(children.get(current, [])):
            visit(child)
        order.append(current)

    visit(key)
    return order


def _trim_program_notes(cores, ledger, workflowy_factory):
    """R2/R6 evidence: one root read and one seal-note read per old-enough core."""
    from oc_common import Workflowy, extract_yaml_block, program_short_name, registry_from_note
    from oc_sessions import PERSIST_RE
    facts = {}

    async def read():
        async with (workflowy_factory or Workflowy)() as wf:
            for core in cores:
                fact = facts[core] = {'name': core, 'seal': ledger[core].get('seal'), 'sealed': False,
                                      'persisted': False, 'root_error': None, 'seal_error': None}
                try:
                    name, note = await wf.read_note(f'[ap:{core}]')
                    fact['name'] = program_short_name(name, core)
                    fact['persisted'] = bool(PERSIST_RE.search(name or ''))
                    # seal_created_ms takes this same root-registry handle, but its
                    # creation clock is NOT a trim input (L-16). No third peek.
                    iface, _ = registry_from_note(html.unescape(note))   # some notes store &quot;
                    fact['seal'] = fact['seal'] or (iface or {}).get('seal')
                except Exception as error:
                    fact['root_error'] = str(error)
                if fact['seal']:
                    try:
                        _name, note = await wf.read_note(fact['seal'])
                        block = extract_yaml_block(html.unescape(note), 'program_seal') or {}
                        fact['sealed'] = (block.get('program_seal') or {}).get('state') == 'sealed'
                    except Exception as error:
                        fact['seal_error'] = str(error)
    try:
        asyncio.run(read())
    except Exception as error:
        for core in cores:
            facts.setdefault(core, {'name': core, 'sealed': False, 'seal_error': str(error)})
    return facts


def _trim_file_bytes(path):
    if not path:
        return 0
    path = Path(path)
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob('*') if p.is_file()) if path.is_dir() else 0


def _claude_run_folder(record, state_root, eid):
    """The host run folder forget removes; the trim estimate and the full original share it."""
    if record.get('run_dir'):
        return Path(record['run_dir']).parent
    return Path(state_root) / eid.removeprefix('cc-') if state_root else None


class OriginalChanged(Exception):
    """The live source no longer matches the verified capture: keep it for the next run."""


def _original_json(value):
    # ASCII escapes keep lone UTF-16 code units from cropped tool output lossless.
    return json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode('ascii')


def _read_unchanged(path, witness=None):
    """Whole file bytes, refusing a file that moved while read or differs from its stored witness."""
    try:
        source = open(path, 'rb')
    except FileNotFoundError:
        raise OriginalChanged(f'{path} is gone since it was verified') from None
    with source:
        before = os.fstat(source.fileno())
        data = source.read()
        after = os.fstat(source.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(data) != after.st_size:
        raise OriginalChanged(f'{path} changed while it was read')
    if witness is not None and (after.st_ino, after.st_size, after.st_mtime_ns) != (
            witness.get('ino'), witness.get('size'), witness.get('mtime_ns')):
        raise OriginalChanged(f'{path} changed since it was verified')
    return data, int(after.st_mtime)


def _publish_original(path, members):
    """Temp file, fsync, atomic replace, then read the published file back member by member."""
    path.parent.mkdir(parents=True, exist_ok=True)
    expected = {name: hashlib.sha256(data).hexdigest() for name, data, _ in members}
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as raw:
            with tarfile.open(fileobj=raw, mode='w:gz', compresslevel=6) as tar:
                for name, data, mtime in members:
                    info = tarfile.TarInfo(name)
                    info.size, info.mtime, info.mode = len(data), mtime, 0o600
                    tar.addfile(info, io.BytesIO(data))
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    try:
        found = {}
        with tarfile.open(path, 'r:gz') as tar:
            for member in tar:
                if not member.isfile() or member.name in found:
                    raise ValueError(f'{path}: unexpected member {member.name}')
                found[member.name] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
        if found != expected:
            raise ValueError(f'{path}: read-back does not match what was written')
    except BaseException:
        path.unlink(missing_ok=True)  # never leave a file that looks like a good original
        raise
    return path.stat().st_size


NEON_REINSTATE_PAGE_ROWS = 200
NEON_REINSTATE_PAGE_BYTES = (1 << 20) - 4096
# N1's live restore measurement slot (P4 §6.1): None until measured, overridden by host reinstate/health booleans.
NEON_RESTORE_RESUMABLE = None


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
    return session_card.phase(c1) in ('starting', 'running', 'waiting', 'recovering')


def _neon_ended(card_or_answer, *, store_identity=None):
    """True only when Neon's current generation is closed with proof on seam 1."""
    return _neon_closed_with_proof(card_or_answer, store_identity=store_identity)


def _neon_run_folder(record, state_root, eid):
    """Neon execution root (every generation + workspace): record['run_dir']'s parent, else <state_root>/antigravity/<uuid>."""
    if isinstance(record, dict) and record.get('run_dir'):
        return Path(record['run_dir']).parent
    return Path(state_root) / 'antigravity' / eid.removeprefix('agy-') if state_root else None


def _neon_safe_native_id(value):
    return isinstance(value, str) and bool(value) and '/' not in value and '\\' not in value and value not in ('.', '..')


def _neon_native_files(native_root, native_session_id):
    """Return [(archive_member_name, disk_path), ...] for a Neon native conversation (empty when absent)."""
    if not native_root or not _neon_safe_native_id(native_session_id):
        return []
    root = Path(native_root)
    cid = native_session_id
    found = []
    conv_dir = root / 'conversations'
    for suffix in ('.db', '.db-wal', '.db-shm'):
        path = conv_dir / (cid + suffix)
        if path.exists() and not path.is_symlink() and path.is_file():
            found.append(('native/conversations/' + path.name, path))
    brain_dir = root / 'brain' / cid
    if brain_dir.is_dir() and not brain_dir.is_symlink():
        for path in sorted(brain_dir.rglob('*')):
            if path.is_symlink() or not path.is_file():
                continue
            found.append(('native/brain/' + cid + '/' + path.relative_to(brain_dir).as_posix(), path))
    return found


def _neon_native_bytes(native_root, native_session_id):
    return sum(_trim_file_bytes(path) for _, path in _neon_native_files(native_root, native_session_id))


def _neon_export_original(host, eid, *, max_attempts=3):
    """Read every stored agy_records and agy_events page of `eid` under one consistent `cut` (P1 rev 13 §5.3)."""
    host_uuid = eid.removeprefix('agy-')
    for _attempt in range(max_attempts):
        records_rows, events_rows, cut, record = [], [], None, None
        changed = False
        after = None
        while True:
            params = {'operation': 'export_original', 'execution_id': eid, 'part': 'records', 'limit': 200}
            if after is not None:
                params['after'] = after
            page = host.call('antigravity', wait=False, **params)
            if page is None:
                raise OriginalChanged(eid + ' is gone since it was verified')
            if not isinstance(page, dict) or page.get('execution_id') != eid or page.get('part') != 'records':
                raise ValueError(f'{eid}: malformed export_original records page')
            page_cut = page.get('cut')
            if not isinstance(page_cut, dict) or not isinstance(page.get('rows'), list):
                raise ValueError(f'{eid}: malformed export_original records page')
            if cut is None:
                cut = page_cut
                record = page.get('record')
                if not isinstance(record, dict):
                    raise OriginalChanged(eid + ' export_original returned no execution record')
                if record.get('forgotten'):
                    raise OriginalChanged(eid + ' is already forgotten on the host; live copy kept')
            elif page_cut != cut:
                changed = True
                break
            records_rows.extend(page['rows'])
            if not page.get('has_more'):
                break
            nxt = page.get('next_after')
            if nxt is None or nxt == after:
                raise ValueError(f'{eid}: export_original records cursor did not advance')
            after = nxt
        if changed:
            continue
        after = None
        while True:
            params = {'operation': 'export_original', 'execution_id': eid, 'part': 'events', 'limit': 200}
            if after is not None:
                params['after'] = after
            page = host.call('antigravity', wait=False, **params)
            if page is None:
                raise OriginalChanged(eid + ' is gone since it was verified')
            if not isinstance(page, dict) or page.get('execution_id') != eid or page.get('part') != 'events':
                raise ValueError(f'{eid}: malformed export_original events page')
            page_cut = page.get('cut')
            if not isinstance(page_cut, dict) or not isinstance(page.get('rows'), list):
                raise ValueError(f'{eid}: malformed export_original events page')
            if page_cut != cut:
                changed = True
                break
            events_rows.extend(page['rows'])
            if not page.get('has_more'):
                break
            nxt = page.get('next_after')
            if nxt is None or nxt == after:
                raise ValueError(f'{eid}: export_original events cursor did not advance')
            after = nxt
        if changed:
            continue
        exec_rows = [r for r in records_rows if isinstance(r, dict)
                     and r.get('kind') == 'execution' and r.get('record_key') == '']
        if len(exec_rows) != 1 or exec_rows[0].get('body') != record:
            raise ValueError(f'{eid}: export_original missing matching execution record row')
        if record.get('execution_id') != eid or record.get('host_uuid') != host_uuid:
            raise ValueError(f'{eid}: export_original execution record identity mismatch')
        return record, records_rows, events_rows, cut
    raise OriginalChanged(f'{eid} changed while reading export_original; live copy kept')


def _neon_original_members(main, *, sources, host, state_root=None):
    """Build the three-part Neon original file list (run folder, native files, agy_records + agy_events)."""
    health = host.call('health', wait=False)
    if not isinstance(health, dict) or 'export_original' not in (health.get('antigravity_operations') or ()):
        raise OriginalChanged('host does not advertise export_original; live copy kept')
    eid = main['id']
    host_uuid = eid.removeprefix('agy-')
    record, records_rows, events_rows, _cut = _neon_export_original(host, eid)
    now = int(time.time())
    files = []
    run_root = _neon_run_folder(record, state_root or health.get('state_root'), eid)
    if run_root and run_root.is_dir():
        prefix = 'run/' + host_uuid + '/'
        for path in sorted(run_root.rglob('*')):
            if path.is_symlink() or not path.is_file():
                continue
            data, mtime = _read_unchanged(path)
            files.append((prefix + path.relative_to(run_root).as_posix(), str(path), data, mtime))
    native_id = record.get('native_session_id')
    if native_id is not None and native_id != '':
        if not _neon_safe_native_id(native_id):
            raise OriginalChanged(f'{eid}: invalid native_session_id {native_id!r}; live copy kept')
        for member_name, path in _neon_native_files(sources.antigravity_root, native_id):
            data, mtime = _read_unchanged(path)
            files.append((member_name, str(path), data, mtime))
    if sources.live_witness(main) != main['witness']:
        raise OriginalChanged(main['key'] + ' changed since it was verified')
    files.append(('agy-records.json', 'host antigravity export_original records ' + eid, _original_json(records_rows), now))
    files.append(('agy-events.json', 'host antigravity export_original events ' + eid, _original_json(events_rows), now))
    return files


def _neon_read_original(manifest, members, mtimes, names, damaged, missing):
    """Validate and decode a format-1 Antigravity full original (P4 rev 2.7 §6.2)."""
    import uuid
    key, ident = manifest['key'], manifest['id']
    host_uuid = ident.removeprefix('agy-')
    try:
        if str(uuid.UUID(host_uuid)) != host_uuid:
            damaged('Antigravity id is not a canonical agy- UUID')
    except ValueError:
        damaged('Antigravity id is not a canonical agy- UUID')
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
    if native_id is not None and native_id != '' and not _neon_safe_native_id(native_id):
        damaged('invalid native_session_id in execution record')
    conv_allowed = ({native_id + s for s in ('.db', '.db-wal', '.db-shm')} if native_id else set())
    for name in names:
        parts = name.split('/')
        allowed = (
            name in ('agy-records.json', 'agy-events.json')
            or (len(parts) >= 3 and parts[0] == 'run' and parts[1] == host_uuid)
            or (bool(native_id) and parts[0] == 'native' and len(parts) == 3
                and parts[1] == 'conversations' and parts[2] in conv_allowed)
            or (bool(native_id) and parts[0] == 'native' and len(parts) >= 4
                and parts[1] == 'brain' and parts[2] == native_id)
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


def _neon_reinstate_pages(rows, *, limit=NEON_REINSTATE_PAGE_ROWS, max_bytes=NEON_REINSTATE_PAGE_BYTES):
    """Yield pages of `rows` in order, each at most `limit` rows and `max_bytes` UTF-8 JSON bytes (at least 1 row)."""
    batch, size = [], 0
    for row in rows:
        encoded = len(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
        if batch and (len(batch) >= limit or size + encoded > max_bytes):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += encoded
    if batch:
        yield batch


def _neon_read_card(host, eid, health, *, wait=False):
    ops = health.get('antigravity_operations') or () if isinstance(health, dict) else ()
    if 'card' in ops:
        return host.call('antigravity', operation='card', execution_id=eid, wait=wait)
    return host.call('antigravity', operation='state', execution_id=eid, wait=wait)


def _restore_antigravity(original, sources, host, item):
    """Restore a Neon original's files without replacement, then call paged reinstate (P4 §6.1 N1.3); an execution-only original sends one empty records page, with running totals checked before commit."""
    if host is None:
        from oc_backend import HostConnection, host_socket
        host = HostConnection(host_socket())
    health = host.call('health', wait=True)
    manifest, record = original['manifest'], original['record']
    eid = manifest['id']
    host_uuid = eid.removeprefix('agy-')
    card_ans = _neon_read_card(host, eid, health, wait=True)
    forgotten_state = _neon_forgotten(card_ans)
    if forgotten_state == 'pending':
        item.update(outcome='forget-pending',
                    detail="forget is still removing this conversation's files; restore again when it is done")
        return []
    already_live = card_ans is not None and forgotten_state is None

    plans = []
    for name, data in original['members'].items():
        if name in ('manifest.json', 'agy-records.json', 'agy-events.json'):
            continue
        parts = name.split('/')
        if parts[0] == 'run':
            target = Path(health['state_root']).joinpath('antigravity', *parts[1:])
        else:
            target = Path(sources.antigravity_root).joinpath(*parts[1:])
        mtime_ns = int(original['mtimes'][name] * 1000000000)
        plans.append((target, data, mtime_ns))
    for target, data, _ in plans:
        if _restore_file_matches(target, data, False) == 'conflict':
            item.update(outcome='conflict', detail='existing target differs; nothing written: ' + str(target))
            return []
    written = []
    for target, data, mtime_ns in plans:
        if _restore_file_matches(target, data, False) == 'equal':
            continue
        status = _restore_link_file(target, data, mtime_ns, False)
        if status == 'conflict':
            item.update(outcome='conflict', detail='a target appeared with differing bytes: ' + str(target),
                        files_written=written)
            return []
        if status == 'written':
            written.append(str(target))
    for target, data, _ in plans:
        if _restore_file_matches(target, data, False) != 'equal':
            item.update(outcome='conflict', detail='target changed after writing: ' + str(target),
                        files_written=written)
            return []
    item['files_written'] = written
    item['cwd'] = record.get('cwd')

    implemented = set(health.get('implemented') or ())
    if not ({'reinstate', 'forget_neon'} <= implemented):
        item.update(outcome='waiting-for-host-restart', detail=(
            'files are back; the host needs N1 (forget_neon and Neon reinstate) via the Manager\'s guarded restart; '
            'then run the same command again'))
        return []

    answer = None
    if not already_live:
        live_early = False
        non_exec = [r for r in original['records'] if not (r['kind'] == 'execution' and r['record_key'] == '')]
        sent = {'records': 0, 'events': 0}
        for part, rows in (('records', non_exec), ('events', original['events'])):
            pages = _neon_reinstate_pages(rows) if rows or part != 'records' or original['events'] else [[]]
            for batch in pages:
                page_ans = host.call('reinstate', execution_id=eid, part=part, rows=batch, wait=True)
                if isinstance(page_ans, dict) and page_ans.get('reinstated') is False and page_ans.get('from') == 'live':
                    live_early = True
                    answer = page_ans
                    break
                sent[part] += len(batch)
                restored = page_ans.get('restored') if isinstance(page_ans, dict) else None
                got_records = restored.get('records') if isinstance(restored, dict) else None
                got_events = restored.get('events') if isinstance(restored, dict) else None
                if (type(got_records) is not int or type(got_events) is not int
                        or got_records != sent['records'] or got_events != sent['events']):
                    item.update(
                        outcome='failed',
                        host=page_ans,
                        detail=(
                            f'files are back; host reinstate running totals mismatch on {part} page '
                            f'(expected records={sent["records"]}, events={sent["events"]}; '
                            f'host reported {restored!r}); commit not sent; run the same command again'
                        ),
                    )
                    return []
            if live_early:
                break
        if not live_early:
            answer = host.call('reinstate', execution_id=eid, commit={'record': record}, wait=True)
        item['host'] = answer

    after = _neon_read_card(host, eid, health, wait=True)
    if after is None or _neon_forgotten(after) is not None:
        item['detail'] = 'files are back; host did not verify the lifted Neon execution; run the same command again'
        return []
    reinstated = bool(isinstance(answer, dict) and answer.get('reinstated'))
    item['outcome'] = 'restored' if written or reinstated else 'already-restored'
    resumable = (answer.get('resumable') if isinstance(answer, dict) and isinstance(answer.get('resumable'), bool)
                 else health.get('antigravity_restore_resumable')
                 if isinstance(health.get('antigravity_restore_resumable'), bool)
                 else False if (not original.get('run_folder')
                                or (record.get('native_session_id') and not original.get('native_files')))
                 else NEON_RESTORE_RESUMABLE)
    if resumable is True:
        item['resumability'] = 'resumable'
        item['detail'] = 'resumable: the next input loads it through session/load'
    else:
        item['resumability'] = 'readable, not resumable'
        item['detail'] = 'readable, not resumable: the conversation reads from History and the original; start a fresh seat for new work'
    return list(manifest['witnesses'])


# @beacon[
#   id=opc-history@_TrimAdapter,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=The per-backend trim interface with its three implementations in this file (_ClaudeTrimAdapter and _OpenCodeTrimAdapter and _NeonTrimAdapter): live and ended and labels and activity and socket and bytes for the rule's per-row decisions; can_trim and can_forget for the gates; original_members for the full original; observe for a completed forget; restore. members and witness are defined and have no caller because trim_plan enumerates each backend itself. The delete itself is not on the interface: prune branches on the backend and calls OpenCode's DELETE or the host's forget.,
# ]
class _TrimAdapter:
    """Per-backend trim interface (P4 rev 2.7 §6.2): Claude, OpenCode and Neon implement the same surface."""
    backend = ''

    def __init__(self, *, sources=None, host=None, records=None, by_id=None, status=None,
                 agy_cards=None, health=None, archived=None):
        self.sources = sources
        self.host = host
        self.records = records if records is not None else {}
        self.by_id = by_id if by_id is not None else {}
        self.status = status if status is not None else {}
        self.agy_cards = agy_cards if agy_cards is not None else {}
        self.health = health if health is not None else {}
        self.archived = archived if archived is not None else {}

    def witness(self, row):
        return self.sources.live_witness(row)

    def can_trim(self, row):
        return True, None, None, None


class _ClaudeTrimAdapter(_TrimAdapter):
    backend = 'claude'

    def members(self, core):
        return [r for r in self.sources.host_list(programs=[core]) if list_program(r) == core]

    def live(self, row):
        from oc_backend import seat_busy
        record = self.records.get(row['id'])
        return record is not None and bool(seat_busy(record))

    def ended(self, row):
        record = self.records.get(row['id'])
        return record is not None and bool(owner_proved_gone(record))

    def activity(self, row):
        recency = list_recency(self.records[row['id']]) if row['id'] in self.records else None
        return recency * 1000 if recency is not None else None

    def socket(self, row):
        return (self.records.get(row['id']) or {}).get('socket') or None

    def labels(self, row):
        raw = (self.records.get(row['id']) or {}).get('labels')
        return raw if isinstance(raw, dict) else {}

    def bytes(self, row):
        if row.get('kind') == 'subagent':
            return {}
        return {
            'claude_transcripts': _trim_file_bytes(row.get('transcript_path')),
            'claude_subagents': _trim_file_bytes(Path(row['transcript_path']).with_suffix('')) if row.get('transcript_path') else 0,
            'claude_runs': _trim_file_bytes(_claude_run_folder(self.records[row['id']], self.health.get('state_root'), row['id'])),
        }

    def can_forget(self, plan_host):
        return bool(plan_host.get('forget'))

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        now = int(time.time())
        record = self.host.call('state', execution_id=main['id'], wait=False)
        transcript = Path(row['transcript_path']) if row.get('transcript_path') else None
        files, folders, seen = [], [], set()
        if transcript:
            prefix = 'projects/' + transcript.parent.name + '/'
            if transcript.exists() or witnesses[main['key']].get('kind') == 'claude-transcript':
                if witnesses[main['key']].get('kind') != 'claude-transcript':
                    raise OriginalChanged(f'{transcript} appeared since {main["key"]} was verified')
                data, mtime = _read_unchanged(transcript, witnesses[main['key']])
                files.append((prefix + transcript.name, str(transcript), data, mtime))
            seen.add(main['key'])
            folders.append((transcript.with_suffix(''), prefix + transcript.stem + '/'))
        elif witnesses[main['key']].get('kind') != 'claude-transcript':
            seen.add(main['key'])
        run = _claude_run_folder(record, state_root, main['id'])
        folders += [(run, 'run/' + run.name + '/')] if run else []
        for folder, name in folders:
            for path in sorted(folder.rglob('*')) if folder.is_dir() else []:
                if path.is_symlink() or not path.is_file():
                    continue
                key = None
                if path.parent == folder / 'subagents' and path.suffix == '.jsonl' and name.startswith('projects/'):
                    key = main['key'] + '/' + path.stem
                    if key not in witnesses:  # forget would delete a conversation History lacks
                        raise OriginalChanged(f'{path} appeared since {main["key"]} was verified')
                    seen.add(key)
                data, mtime = _read_unchanged(path, witnesses.get(key))
                files.append((name + path.relative_to(folder).as_posix(), str(path), data, mtime))
        if set(keys) - seen:
            raise OriginalChanged('no transcript for ' + ', '.join(sorted(set(keys) - seen)))
        files.append(('host-record.json', 'host state ' + main['id'], _original_json(record), now))
        return files

    def observe(self, row):
        record = self.host.call('state', execution_id=row['id'], wait=False)
        return bool(record.get('archived') and not record.get('forget_pending'))

    def restore(self, original, sources, host, item):
        return _restore_claude(original, sources, host, item)


class _OpenCodeTrimAdapter(_TrimAdapter):
    backend = 'opencode'

    def members(self, core):
        return [info for info in self.by_id.values() if _core((info.get('metadata') or {}).get('program')) == core]

    def live(self, row):
        return self.status.get(row['id'], 'idle') != 'idle'

    def ended(self, row):
        return not self.live(row)

    def activity(self, row):
        updated = ((self.by_id.get(row['id']) or {}).get('time') or {}).get('updated')
        return updated if type(updated) in (int, float) else None

    def socket(self, row):
        meta = (self.by_id.get(row['id']) or {}).get('metadata')
        return (meta.get('socket') or None) if isinstance(meta, dict) else None

    def labels(self, row):
        meta = (self.by_id.get(row['id']) or {}).get('metadata')
        return meta if isinstance(meta, dict) else {}

    def bytes(self, row):
        return {'opencode': self.archived[row['key']]['raw_bytes']}

    def can_forget(self, plan_host):
        return True

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        now = int(time.time())
        try:
            info = self.sources.opencode_session(main['id'])  # clocks BEFORE messages, as archived
            messages = self.sources.opencode_messages(main['id'])
        except oc_client.OpenCodeError as error:
            if error.status == 404:
                raise OriginalChanged(main['key'] + ' is gone since it was verified') from None
            raise
        if opencode_witness(info, messages) != main['witness']:
            raise OriginalChanged(main['key'] + ' changed since it was verified')
        return [('session.json', 'GET /api/session/' + main['id'], _original_json(info), now),
                ('messages.json', 'GET /api/session/' + main['id'] + '/message', _original_json(messages), now)]

    def observe(self, row):
        return True

    def restore(self, original, sources, host, item):
        return _restore_opencode(original, sources, item)


# @beacon[
#   id=opc-history@_NeonTrimAdapter,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=Self-contained Neon trim adapter (P4 rev 2.7 §6.2): selects stored program members, judges live/ended by seam 1 card/1 closed-with-proof, gates eligibility on host export_original and forget_neon, reads 3-part originals via P1 export_original, observes tombstones via card forgotten without pending, and restores via paged reinstate. The original copies the native conversations/<id>.db and brain/<id>/ under ~/.gemini/antigravity-cli and the restore writes them back without replacing any; nothing here or in the host's forget deletes them or touches Antigravity's shared index.,
# ]
class _NeonTrimAdapter(_TrimAdapter):
    backend = 'antigravity'

    def members(self, core):
        return [c for c in self.sources.antigravity_select('program', f'[ap:{core}]')
                if isinstance(c, dict) and c.get('execution_id') and _core(c.get('program')) == core]

    def live(self, row):
        card = self.agy_cards.get(row['id'])
        return _neon_live(card)

    def ended(self, row):
        card = self.agy_cards.get(row['id'])
        return _neon_ended(card)

    def activity(self, row):
        card = self.agy_cards.get(row['id']) or {}
        raw = (card.get('recency') or card.get('last_input_at') or card.get('updated_at')
               or card.get('created') or card.get('first_launched_at'))
        return stamp_ms(raw)

    def socket(self, row):
        card = self.agy_cards.get(row['id']) or {}
        if card.get('socket'):
            return card['socket']
        c1 = card.get('card1') if isinstance(card.get('card1'), dict) else {}
        return ((c1.get('identity') or {}).get('socket') or None) if isinstance(c1.get('identity'), dict) else None

    def labels(self, row):
        raw = (self.agy_cards.get(row['id']) or {}).get('labels')
        return raw if isinstance(raw, dict) else {}

    def bytes(self, row):
        card = self.agy_cards.get(row['id']) or {}
        run = _neon_run_folder(card, self.health.get('state_root'), row['id'])
        return {
            'antigravity_runs': _trim_file_bytes(run),
            'antigravity_native': _neon_native_bytes(self.sources.antigravity_root, card.get('native_session_id')),
        }

    def can_trim(self, row):
        ops = self.health.get('antigravity_operations') or ()
        if 'export_original' not in ops:
            return False, 'R3', 'host does not advertise export_original', row['key']
        if 'forget_neon' not in (self.health.get('implemented') or ()):
            return False, 'R3', 'host does not advertise forget_neon', row['key']
        return True, None, None, None

    def can_forget(self, plan_host):
        return bool(plan_host.get('forget_neon'))

    def original_members(self, main, row, keys, witnesses, *, state_root=None):
        return _neon_original_members(main, sources=self.sources, host=self.host, state_root=state_root)

    def observe(self, row):
        ans = _neon_read_card(self.host, row['id'], self.health, wait=False)
        return _neon_forgotten(ans) == 'complete'

    def restore(self, original, sources, host, item):
        return _restore_antigravity(original, sources, host, item)


_TRIM_ADAPTERS = {
    'claude': _ClaudeTrimAdapter,
    'opencode': _OpenCodeTrimAdapter,
    'antigravity': _NeonTrimAdapter,
}


def _trim_adapters(**context):
    return {name: cls(**context) for name, cls in _TRIM_ADAPTERS.items()}


# @beacon[
#   id=opc-history@write_originals,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Write and read back full Claude, OpenCode or Neon originals before deletion through the per-backend trim adapters, preserving exact witnesses and hashes; Neon holds run folder, native conversation files and P1 export_original agy_records/agy_events under one cut. Source changes or original failures keep the conversation live without limiting archival capture or verification.,
# ]
def write_originals(con, settings, row, removed, *, sources, host, state_root=None):
    """Everything one deletion removes, compressed beside the backups; returns the verified files.

    OpenCode: one file per removed session (session.json, messages.json). Claude: one file for
    the main conversation, holding its transcript, its folder and run folder, and host-record.json.
    Neon: one file for the execution, holding its run folder, native conversation files
    (conversations/<id>.db with -wal/-shm and brain/<id>/ when a native_session_id exists), and
    agy-records.json + agy-events.json from P1's export_original under one cut.
    Each file carries manifest.json (keys, stored witnesses, sources, sizes, SHA-256).
    The host-state observation stays fast even on a supplied required connection.
    """
    stored = {r['key']: dict(r) for r in con.execute(
        f"SELECT key,backend,id,program_core,title,created_at,witness,source_json FROM sessions WHERE key IN "
        f"({','.join('?' for _ in removed)})", tuple(removed))}
    missing = sorted(set(removed) - set(stored))
    if missing:
        raise OriginalChanged('not archived: ' + ', '.join(missing))
    groups = ([[key] for key in removed] if row['backend'] in ('opencode', 'antigravity')
              else [[row['key']] + [key for key in removed if key != row['key']]])
    adapters = _trim_adapters(sources=sources, host=host)
    written = []
    for keys in groups:
        main, now = stored[keys[0]], int(time.time())
        witnesses = {key: json.loads(stored[key]['witness']) for key in keys}
        files = adapters[main['backend']].original_members(main, row, keys, witnesses, state_root=state_root)
        manifest = {'format': 'session-history-original', 'format_version': 1, 'key': main['key'],
                    'backend': main['backend'], 'id': main['id'], 'program_core': main['program_core'],
                    'title': main['title'], 'created_at': main['created_at'], 'written_at': now_ms(),
                    'witnesses': witnesses, 'files': [{'name': name, 'source': source, 'bytes': len(data),
                    'sha256': hashlib.sha256(data).hexdigest()} for name, source, data, _ in files]}
        members = [('manifest.json', json.dumps(manifest, ensure_ascii=True, indent=1).encode('ascii'), now)]
        members += [(name, data, mtime) for name, _source, data, mtime in files]
        path = Path(settings.originals_dir) / period_for(main['created_at']) / (main['key'].replace(':', '-') + '.tar.gz')
        written.append({'key': main['key'], 'path': str(path), 'bytes': _publish_original(path, members),
                        'files': len(files)})
    return written


# @beacon[
#   id=opc-history@freestanding_keeps,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=What trimming keeps whatever its age: the current primary Manager and every listed sub-session, the watch, the inbox and allocator agents (oc.sh managers' own state), every parked seat base, and every live doorbell waiter's target and holder. Any unreadable source returns an error that holds every freestanding conversation and every Manager.,
# ]
def freestanding_keeps():
    """``{'conversations': {id: (rule, reason)}, 'targets': [wait targets], 'error': str | None}``, read once per plan."""
    keeps, targets = {}, []
    try:
        import oc_managers
        state = asyncio.run(oc_managers.manager_state())
        if not state.get('current'):
            raise ValueError('no current primary Manager found')
        for entry in state.get('sessions') or []:
            for conv in [entry.get('conversation') or {}] + list(entry.get('others') or []):
                if conv.get('id'):
                    keeps[conv['id']] = ('R5', f"Manager-Session-{entry.get('id')} ({entry.get('kind')}, {entry.get('state')}) is current")
        for name, conv in (('the watch', (state.get('watch') or {}).get('conversation')),
                           ("programs' ask target", (state.get('programs_ask') or {}).get('conversation'))):
            if isinstance(conv, dict) and conv.get('id'):
                keeps.setdefault(conv['id'], ('R1', f'{name} runs here'))
        for name in ('inbox_agent', 'allocator'):
            agent = state.get(name) or {}
            if agent.get('status') == 'unknown':
                raise ValueError(f"{name} unreadable: {agent.get('reason')}")
            if agent.get('session'):
                keeps.setdefault(agent['session'], ('R1', f"the current {name.replace('_', ' ')}"))
        import oc_seat
        for handle, sid in oc_seat.read_map().items():
            keeps.setdefault(sid, ('R1', f'parked seat base {handle}'))
        import oc_doorbells
        from oc_socket_wait import canonical
        for waiter in oc_doorbells.registered_waiters():
            if waiter.get('target'):
                targets.append(canonical(waiter['target']))
            if waiter.get('conversation'):
                keeps.setdefault(waiter['conversation'], ('R3', 'holds a live wait'))
    except BaseException as error:  # noqa: BLE001 — SystemExit from a bad seat map included: nothing is judged
        if isinstance(error, KeyboardInterrupt):
            raise
        return {'conversations': {}, 'targets': [], 'error': f'{type(error).__name__}: {error}'[:300]}
    return {'conversations': keeps, 'targets': targets, 'error': None}


def _waited_on(ident, socket, targets):
    """A live doorbell waiter names this conversation: its exact id, a unique-looking id prefix, or its socket."""
    from oc_socket_wait import canonical
    handle = canonical(socket) if isinstance(socket, str) and socket else None
    return any(t == ident or t == handle or (len(t) >= 11 and ident.startswith(t)) for t in targets if t)


# Session ids a program's own state may name: a Claude id whole or by its first 8 hex, a bare native UUID, an OpenCode
# id whole or by a prefix of at least 8 characters after ses_.
_NAMED_CC = re.compile(r'(?<![0-9A-Za-z])cc-([0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)(?![0-9a-f])')
_NAMED_AGY = re.compile(r'(?<![0-9A-Za-z])agy-([0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)(?![0-9a-f])')
_NAMED_UUID = re.compile(r'(?<![0-9A-Za-z-])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9A-Za-z])')
_NAMED_SES = re.compile(r'(?<![0-9A-Za-z_])ses_[0-9A-Za-z]{8,}')


def _state_names(texts):
    """Every session id the texts name (whole ids and the short prefixes agents write), for _named."""
    names = set()
    for text in texts:
        text = html.unescape(text or '')
        names.update('cc-' + m.group(1) for m in _NAMED_CC.finditer(text))
        names.update('agy-' + m.group(1) for m in _NAMED_AGY.finditer(text))
        names.update('cc-' + m.group(0) for m in _NAMED_UUID.finditer(text))
        names.update(m.group(0) for m in _NAMED_SES.finditer(text))
    return names


def _named(ident, names):
    """The program's state names this session: its exact id, or a short prefix of it (cc- + 8 hex, ses_ + 8)."""
    return ident in names or any(len(name) >= 11 and ident.startswith(name) for name in names)


def _state_handles(texts):
    """Every Anchor Point handle the texts name, canonical: a baton may name a session by its socket alone."""
    from oc_socket_wait import canonical
    return {canonical(f'[ap:{core}]') for text in texts for core in re.findall(r'\[ap:([0-9A-Z]{6})\]', html.unescape(text or ''))}


# @beacon[
#   id=opc-history@relay_named,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Session ids named anywhere in relay state files; a BACK resumes its leg. Each call lists and reads files afresh; a prune-local SHA-256 cache reuses expensive decoding and regex extraction only for identical bytes, even if timestamps did not change. New or changed bytes are extracted, removed files leave the answer, and read failures still hold trimming. No cached eligibility or verification.,
# ]
def relay_named(cache=None):
    """Read relay references, reusing extraction only for identical bytes.

    A BACK resumes a leg's own seat. Scan the same whole texts, not a second
    interpretation of relay JSON. Every recheck rereads and hashes the bytes:
    size/mtime/ctime can all stay equal across rapid same-size writes. No error,
    directory observation, or verification result is cached.
    """
    from oc_relay import state_root
    folder = state_root()
    cache = {} if cache is None else cache
    try:
        paths = sorted(path for path in folder.iterdir() if path.suffix == '.json')
    except FileNotFoundError:
        cache.clear()
        return set()
    names, present = set(), set(paths)
    for path in paths:
        data = path.read_bytes()
        digest = hashlib.sha256(data).digest()
        hit = cache.get(path)
        if hit is None or hit[0] != digest:
            found = _state_names([data.decode('utf-8')])
            cache[path] = digest, found
        else:
            found = hit[1]
        names.update(found)
    for path in set(cache) - present:
        del cache[path]
    return names


def program_newest(points, days, now):
    """(newest, woke) for a program that is not sealed: the activity its sessions' idleness is measured against.

    `points` are its sessions' last-activity times (ms). Normally the newest of them (Dan's rule). When the newest run of
    activity (points at most `days` apart) began less than `days` ago, after a quiet spell longer than `days`, the
    program is measured as it was before it woke, from the newest activity before that spell: so a question to its
    Conductor after a holiday never, by itself, makes a session trimmable. `woke` then says when it woke and from what."""
    points = sorted({p for p in points if type(p) in (int, float)}, reverse=True)
    if not points:
        return None, None
    gap, start = days * 86400000, 0
    while start + 1 < len(points) and points[start] - points[start + 1] <= gap:
        start += 1
    if start + 1 < len(points) and now - points[start] < gap:
        return points[start + 1], {'woke_at': points[start], 'measured_from': points[start + 1]}
    return points[0], None


# @beacon[
#   id=opc-history@program_trim_state,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=What trimming inside a program that is not sealed reads from Workflowy, once per program with a candidate: root and ConductorState references, then each remaining socket's newest landing from read_landing; a current PARTIAL holds its conversation. A seal not reopened, or anything unreadable or unparseable, holds the program.,
# ]
def program_trim_state(wanted, workflowy_factory):
    """{core: {'name', 'persisted', 'error', 'names', 'handles', 'sockets': {handle: None | 'partial' | 'unreadable: …'}}}.

    `wanted` maps each core to [(session id, socket), …], its candidates; a socket is read only for a candidate the
    program's state names neither by id nor by socket. Failures are per core (a socket failure only for that socket).
    `names` and `handles` are sorted lists, so the plan file holds them and the executor's recheck reuses them."""
    from oc_common import Workflowy, extract_yaml_block, note_json, program_short_name
    from oc_registry import STATE_TITLE, live_registry
    from oc_archive_inventory import decode_record, title
    from oc_sessions import PERSIST_RE
    from oc_socket_wait import canonical
    from oc_landing import read_landing
    out = {core: {'name': core, 'persisted': False, 'error': None, 'names': [], 'handles': [], 'sockets': {}}
           for core in wanted}

    async def read_state(wf, core):
        fact = out[core]
        name, note = await wf.read_note(f'[ap:{core}]')
        note = html.unescape(note or '')
        fact['name'], fact['persisted'] = program_short_name(name, core), bool(PERSIST_RE.search(name or ''))
        interface, _ = live_registry(note)
        if not isinstance(interface, dict):
            raise ValueError('the root note has no readable program_interface')
        if interface.get('seal'):
            _, seal = await wf.read_note(str(interface['seal']))
            block = extract_yaml_block(html.unescape(seal or ''), 'program_seal') or {}
            state = (block.get('program_seal') or {}).get('state')
            if state != 'reopened':
                raise ValueError(f"its seal note says state {state or 'unreadable'} and the seal ledger has no line")
        texts = [note]
        if re.search(r'^\s*quick_state:', note, re.M):
            if not isinstance((extract_yaml_block(note, 'quick_state') or {}).get('quick_state'), dict):
                raise ValueError('quick_state does not parse')
        else:
            pointer = interface.get('state')
            if not pointer:
                reply = note_json(await wf.call('node', 'scry', {'root_handle': f'[ap:{core}]', 'depth': 1,
                                                                'allow_anchor_dock': True, 'size_limit': 0}))
                if not isinstance(reply, dict) or reply.get('success') is False or not isinstance(reply.get('root'), dict):
                    raise ValueError('its children could not be listed: ' + str(reply)[:200])
                titled = [child for child in reply.get('children') or []
                          if isinstance(child, dict) and STATE_TITLE.match(title({'name': child.get('name')}))]
                if len(titled) > 1:
                    raise ValueError('two root children are titled ⚙️ ConductorState ·')
                pointer = titled[0].get('id') if titled else None
            if pointer:
                _, state_note = await wf.read_note(str(pointer))
                if decode_record(html.unescape(state_note or ''), 'conductor_state') is None:
                    raise ValueError(f'its ConductorState {pointer} does not parse')
                texts.append(state_note)
        fact['names'], fact['handles'] = sorted(_state_names(texts)), sorted(_state_handles(texts))

    async def read():
        async with (workflowy_factory or Workflowy)() as wf:
            for core, candidates in wanted.items():
                try:
                    await read_state(wf, core)
                except Exception as error:
                    out[core]['error'] = f'{type(error).__name__}: {error}'[:300]
                    continue
                for ident, socket in candidates:
                    sockets = out[core]['sockets']
                    if (not socket or socket in sockets or _named(ident, out[core]['names'])
                            or canonical(socket) in out[core]['handles']):
                        continue
                    try:
                        _, body = await wf.read_note(socket)
                        marker = read_landing(html.unescape(body or ''))
                        sockets[socket] = 'partial' if marker.state == 'partial' else None
                    except Exception as error:
                        sockets[socket] = f'unreadable: {error}'[:200]

    try:
        asyncio.run(read())
    except Exception as error:
        for fact in out.values():
            fact['error'] = fact['error'] or f'Workflowy unavailable: {error}'[:300]
    return out


# @beacon[
#   id=opc-history@trim_plan,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=The one R1-R7 trim rule holds sealed programs by Keep or their program star, as Dan ruled, and uses the later of their configured seal-age deadline and the fixed seven-day meta.keep_rule_since grace. New programs are not starred at birth. An unreadable or lineage-less star store still holds everything; session stars retain their unsealed and freestanding holds. Backend decisions route through per-backend trim adapters (Claude, OpenCode, Neon); Neon is judged by R1-R7 behind closed-with-proof (seam 1), host export_original and forget_neon.,
# ]
def trim_plan(now=None, *, con=None, settings=None, sources=None, host=None, workflowy_factory=None,
              pins=None, older_than_days=None, ledger=None, program_facts=None, recheck_key=None, exports=None,
              programs=None, automatic=False, keeps=None, program_states=None, relay_cache=None):
    """Plan R1..R7 without writes across Claude, OpenCode and Neon through per-backend trim adapters.

    A freestanding conversation (no program) is judged here too: ended on its backend, idle at least
    trim_freestanding_days, not starred, and not one freestanding_keeps names (``keeps`` reuses the
    plan's own observation in the executor's recheck, as program_facts does).

    A program with no seal-ledger line is not sealed: its conversations are judged one by one (R2), each
    measured against the program's own newest activity (program_newest), never the clock alone. Every
    keep is structural and ignores age: the program's state names it (program_trim_state: the root note,
    quick_state, ConductorState), it is the newest Conductor, a pre-pass or fork base, a relay leg, its
    socket holds a PARTIAL, a live wait or a session star holds it. A program star does not hold a program
    that is not sealed. Workflowy is read only for programs with a candidate, and
    ``program_states`` reuses that observation in the executor's recheck.

    Cheap excluded programs use the archive/OC census: their Claude and Neon members are
    labelled archive-only, not claimed to be a live enumeration. recheck_key is
    the executor's projection: R3/R4 still see the whole program, while R7 reads
    only the conversations that this deletion would remove. program_facts holds
    only the original two Workflowy observations, never a cached verified result.
    Host observations explicitly opt out of a supplied connection's required wait.
    The default star store and WSL lock come together from this plan's settings.
    Automatic sweeps keep restored_at rows; explicit prune ignores that fact.
    relay_cache reuses only extraction of identical relay bytes within one prune;
    every recheck lists, reads and hashes again, propagating unreadable sources.
    R4 trusts marks only with a fresh ok standing (including lineage); without
    it every program is held. Keep or a program star holds a sealed program whole.
    A session star holds its conversation in a program not
    sealed or of no program, never a sealed program's. Eligibility uses the
    configured seal-age deadline and a fixed seven-day keep_rule_since grace,
    written by the first Keep sweep; an age override changes only the seal age.
    Neon rows follow R1..R7 once closed with proof on seam 1 and while the host
    advertises both export_original and forget_neon.
    """
    from oc_backend import HostConnection, host_socket
    from oc_socket_wait import canonical
    start = time.perf_counter()
    now, settings, sources = now if now is not None else now_ms(), settings or oc_history_settings.load(), sources or Sources()
    days = settings.trim_sealed_days if older_than_days is None else older_than_days
    ledger = oc_seal_ledger.read() if ledger is None else ledger
    pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars')) if pins is None else pins
    standing = pins.standing()
    pinned = standing['pins']
    owned = con is None
    if owned:
        con = open_archive(settings.archive_path, readonly=True)
    try:
        keep_since = int(meta_get(con, 'keep_rule_since') or 0)
        columns = 'key,unit_key,backend,id,native_uuid,program_core,parent_key,kind,role,title,source_json,raw_bytes,pruned_at'
        # Read-only plans also work before the first writer migrates a V1 archive.
        if con and 'restored_at' in {r[1] for r in con.execute('PRAGMA table_info(sessions)')}:
            columns += ',restored_at'
        archived = {r['key']: dict(r) for r in con.execute('SELECT ' + columns + ' FROM sessions')} if con else {}
        rows = {key: {**row, 'evidence': 'archive-only'} for key, row in archived.items()}
        failures, infos, oc_error = [], [], None
        try:
            infos = sources.opencode_sessions()
        except Exception as error:
            oc_error = str(error)
            failures.append({'source': 'opencode', 'reason': oc_error})
        by_id = {s['id']: s for s in infos}
        parents = {'opencode:' + sid: 'opencode:' + s['parentID'] if s.get('parentID') else None
                   for sid, s in by_id.items()}
        attributed = programs_for_opencode(by_id)
        cores = {'opencode:' + sid: value[0] for sid, value in attributed.items()}
        for sid, info in by_id.items():
            key, (core, fields, unclear) = 'opencode:' + sid, attributed[sid]
            unit = unit_key(key, core, parents, cores)
            core = unit.removeprefix('program:') if unit.startswith('program:') else None
            rows[key] = {**archived.get(key, {}), 'key': key, 'id': sid, 'backend': 'opencode',
                         'unit_key': unit, 'program_core': core, 'parent_key': parents[key],
                         'kind': 'subagent' if info.get('parentID') else 'session',
                         'role': (fields or {}).get('kind'), 'title': info.get('title'),
                         'manager': bool((fields or {}).get('manager')), 'evidence': 'live',
                         **({'unclear': unclear} if unclear and not core else {})}
        all_cores = set(ledger) | {r['program_core'] for r in rows.values() if r.get('program_core')}
        if programs is not None:
            all_cores &= {_core(handle) or handle for handle in programs}
        target = (rows.get(recheck_key) or archived.get(recheck_key) or {}) if recheck_key else {}
        if recheck_key:
            all_cores = {target.get('program_core')} - {None}
        # Conversations of no program are judged in this plan unless it is scoped to programs or rechecks a member.
        loose = programs is None and not target.get('program_core')
        free_days, member_days = settings.trim_freestanding_days, settings.trim_program_idle_days
        eligible_at = {core: max(ledger[core]['sealed_at'] + days * 86400000,
                                keep_since + 7 * 86400000 if keep_since else 0)
                       for core in all_cores if core in ledger}
        old = sorted(core for core, at in eligible_at.items() if at <= now)
        facts = (program_facts if program_facts is not None else _trim_program_notes(old, ledger, workflowy_factory)) if old else {}
        viable = [core for core in old if facts.get(core, {}).get('sealed')]
        # A program with no seal-ledger line is not sealed: its conversations are judged one by one (R2).
        unsealed = sorted(core for core in all_cores if core not in ledger)
        records, host_errors, health = {}, {}, {}
        agy_cards, agy_errors, agy_loose_error, agy_listing = {}, {}, None, None
        status_ok, status = True, {}
        loose_error, listing = None, None
        if loose and (not recheck_key or recheck_key.startswith('claude:')):
            # Every host record of no program (or the one rechecked), before any program's enumeration. Every record
            # (all=True) is History's remembered host rows brought current through the host's changes question
            # (RememberedHostRows: the keys the trim rules read), never a whole-inventory read.
            selector = {'execution_ids': [recheck_key.removeprefix('claude:')]} if recheck_key else {'all': True}
            try:
                listing = sources.host_list(**selector)
                for record in listing:
                    if isinstance(record, dict) and record.get('execution_id') and list_program(record) is None:
                        records[record['execution_id']] = record
            except Exception as error:
                loose_error = str(error)
                failures.append({'source': 'claude', 'core': None, 'reason': str(error)})
        if loose and (not recheck_key or recheck_key.startswith('antigravity:')):
            try:
                if recheck_key:
                    found = sources.antigravity_select('execution_id', recheck_key.removeprefix('antigravity:'))
                else:
                    agy_listing = sources.antigravity_list()
                    found = agy_listing
                for card in found:
                    if isinstance(card, dict) and card.get('execution_id') and _core(card.get('program')) is None:
                        agy_cards[card['execution_id']] = card
            except Exception as error:
                agy_loose_error = str(error)
                failures.append({'source': 'antigravity', 'core': None, 'reason': str(error)})
        loose_live = loose and (bool(records) or bool(agy_cards)
                                or any(r['evidence'] == 'live' and not r.get('program_core') for r in rows.values()))
        if unsealed:
            # Every host record of the programs not sealed, tombstones included: the whole listing when it was read.
            try:
                for record in listing if listing is not None and not recheck_key else sources.host_list(programs=unsealed):
                    if isinstance(record, dict) and record.get('execution_id') and list_program(record) in set(unsealed):
                        records[record['execution_id']] = record
            except Exception as error:
                host_errors.update(dict.fromkeys(unsealed, str(error)))
                failures.append({'source': 'claude', 'core': None, 'reason': 'programs not sealed: ' + str(error)})
            if agy_listing is not None and not recheck_key:
                for card in agy_listing:
                    if isinstance(card, dict) and card.get('execution_id') and _core(card.get('program')) in set(unsealed):
                        agy_cards[card['execution_id']] = card
            else:
                for core in unsealed:
                    try:
                        for card in sources.antigravity_select('program', f'[ap:{core}]'):
                            if isinstance(card, dict) and card.get('execution_id') and _core(card.get('program')) == core:
                                agy_cards[card['execution_id']] = card
                    except Exception as error:
                        agy_errors[core] = str(error)
                        failures.append({'source': 'antigravity', 'core': core, 'reason': str(error)})
        unsealed_opencode = any(r['evidence'] == 'live' and r['backend'] == 'opencode' and r.get('program_core') in unsealed
                                for r in rows.values())
        if viable or loose_live or unsealed_opencode:
            status_ok, status = sources.opencode_status() if oc_error is None else (False, {})
        if viable:
            for core in viable:
                try:
                    for record in sources.host_list(programs=[core]):
                        if list_program(record) == core:  # old hosts may ignore the selector
                            records[record['execution_id']] = record
                except Exception as error:
                    host_errors[core] = str(error)
                    failures.append({'source': 'claude', 'core': core, 'reason': str(error)})
                try:
                    for card in sources.antigravity_select('program', f'[ap:{core}]'):
                        if isinstance(card, dict) and card.get('execution_id') and _core(card.get('program')) == core:
                            agy_cards[card['execution_id']] = card
                except Exception as error:
                    agy_errors[core] = str(error)
                    failures.append({'source': 'antigravity', 'core': core, 'reason': str(error)})
        if viable or loose_live or bool(agy_cards):
            try:
                host = host or HostConnection(host_socket())
                health = host.call('health', wait=False)
            except Exception as error:
                failures.append({'source': 'host-health', 'reason': str(error)})
        for eid, record in records.items():
            core, key = list_program(record), 'claude:' + eid
            unit = 'program:' + core if core else archived.get(key, {}).get('unit_key') or 'session:' + key
            path = record.get('native_transcript_path_expected')
            if not path:
                transcript = sources.transcripts().get(key)
                path = str(transcript.path) if transcript else None
            rows[key] = {**archived.get(key, {}), 'key': key, 'id': eid, 'backend': 'claude',
                         'unit_key': unit, 'program_core': core, 'parent_key': None,
                         'kind': 'session', 'role': record.get('role'),
                         'title': (record.get('labels') or {}).get('title') or eid, 'evidence': 'live',
                         'transcript_path': path, 'already_archived': bool(record.get('archived'))}
            if path:
                for child in sorted((Path(path).with_suffix('') / 'subagents').glob('agent-*.jsonl')):
                    child_key = key + '/' + child.stem
                    rows[child_key] = {**archived.get(child_key, {}), 'key': child_key,
                        'id': child_key.removeprefix('claude:'), 'backend': 'claude', 'unit_key': unit,
                        'program_core': core, 'parent_key': key, 'kind': 'subagent', 'role': 'subagent',
                        'title': child.stem, 'evidence': 'live', 'delete_with': key, 'transcript_path': str(child)}
        for eid, card in agy_cards.items():
            core, key = _core(card.get('program')), 'antigravity:' + eid
            unit = 'program:' + core if core else archived.get(key, {}).get('unit_key') or 'session:' + key
            forgotten_state = _neon_forgotten(card)
            rows[key] = {**archived.get(key, {}), 'key': key, 'id': eid, 'backend': 'antigravity',
                         'unit_key': unit, 'program_core': core, 'parent_key': None,
                         'kind': 'session', 'role': card.get('role'),
                         'title': (card.get('labels') or {}).get('title') or archived.get(key, {}).get('title') or eid,
                         'evidence': 'live', 'already_archived': forgotten_state is not None,
                         'forget_pending': forgotten_state == 'pending'}
        adapters = _trim_adapters(sources=sources, host=host, records=records, by_id=by_id, status=status,
                                  agy_cards=agy_cards, health=health, archived=archived)
        live = {key: r for key, r in rows.items() if r['evidence'] == 'live'}
        selected = set(_trim_descendants(live, recheck_key)) if recheck_key else set(rows)
        groups = []
        exports = exports or ExportIndex(settings)

        def exclude(row, rule, reason, blocked_by=None):
            row.update(eligible=False, rule=rule, reason=reason, blocked_by=blocked_by)

        def is_manager(row):
            return (row.get('manager') or str(row.get('role') or '').lower() == 'manager'
                    or str(archived.get(row['key'], {}).get('role') or '').lower() == 'manager')

        def kept(ident):
            """(rule, reason) when freestanding_keeps names this conversation or could not be read; else None."""
            nonlocal keeps
            if keeps is None:
                keeps = freestanding_keeps()
            if keeps.get('error'):
                return 'R1', 'current Managers, standing agents and live waits unreadable: ' + keeps['error']
            return keeps['conversations'].get(ident)

        def tree_root(key):
            seen = set()
            while rows.get(key, {}).get('parent_key') in rows and key not in seen:
                seen.add(key)
                key = rows[key]['parent_key']
            return key

        def activity(row):
            """A conversation's last activity in ms, delegated to its per-backend trim adapter."""
            return adapters[row['backend']].activity(row)

        def socket_of(row):
            return adapters[row['backend']].socket(row)

        def verify_and_admit(row):
            ok_cap, cap_rule, cap_reason, cap_by = adapters[row['backend']].can_trim(row)
            if not ok_cap:
                exclude(row, cap_rule, cap_reason, cap_by)
                return
            ok, reason = verified(row['key'], con=con, settings=settings, sources=sources, exports=exports)
            row['verification'] = reason
            if ok:
                row.update(eligible=True, rule=None, reason='ok', blocked_by=None)
            else:
                exclude(row, 'R7', reason)

        # A session some other session was forked from (a pre-pass, a seat or a seat base) can be forked again.
        fork_bases = set()
        for record in listing if listing is not None else records.values():
            labels = record.get('labels') if isinstance(record, dict) and isinstance(record.get('labels'), dict) else {}
            if labels.get('seat_base'):
                fork_bases.add(labels['seat_base'])
        for card in agy_listing if agy_listing is not None else agy_cards.values():
            labels = card.get('labels') if isinstance(card, dict) and isinstance(card.get('labels'), dict) else {}
            if labels.get('seat_base'):
                fork_bases.add(labels['seat_base'])
        for info in by_id.values():
            meta = info.get('metadata') if isinstance(info.get('metadata'), dict) else {}
            fork_bases.update(meta[field] for field in ('seat_base', 'warm_sid') if meta.get(field))
        pending = {}   # core -> its candidates awaiting the program's own state (R2, not sealed)
        relay, relay_error = set(), None
        if unsealed:
            try:
                relay = relay_named(relay_cache)
            except Exception as error:   # a relay series' legs cannot be told apart: no program not sealed is trimmed
                relay_error = f'{type(error).__name__}: {error}'[:300]
                failures.append({'source': 'relay', 'reason': relay_error})

        def judge_unsealed(core, group, members):
            """R2 for a program that is not sealed: whole-program holds (unreadable sources), then each conversation on
            its own (pass 1). A program ★ is not a hold here; a session ★ is."""
            group.update(sealed=False, unsealed=True, newest_activity=None, woke=None)
            mains = [r for r in members if not r.get('delete_with')]
            opencode = any(r['backend'] == 'opencode' and r['evidence'] == 'live' for r in members)
            problem = None
            if core in host_errors:
                problem = ('R3', 'Claude live membership is unavailable: ' + host_errors[core], 'claude:program:' + core)
            elif core in agy_errors:
                problem = ('R3', 'Neon live membership is unavailable: ' + agy_errors[core], 'antigravity:program:' + core)
            elif oc_error or (opencode and not status_ok):
                problem = ('R3', 'OpenCode live status is unavailable' + (': ' + oc_error if oc_error else ''), 'opencode:*')
            elif relay_error:
                problem = ('R2', 'relay series state unreadable: ' + relay_error, 'relay')
            elif standing['state'] != 'ok':   # session stars cannot be told: the whole program stays
                problem = ('R4', f"★ store {standing['state']}: {standing['path']}"
                           + (f" ({standing['detail']})" if standing['detail'] else ''), 'star-store')
            if problem:
                group['exclusion'] = dict(zip(('rule', 'reason', 'blocked_by'), problem))
                for row in members:
                    exclude(row, *problem)
                return
            points = [list_recency(record) * 1000 for record in records.values()
                      if list_program(record) == core and list_recency(record) is not None]
            points += [activity(r) for r in members if r['backend'] != 'claude' and r['evidence'] == 'live']
            newest, woke = program_newest(points, member_days, now)
            group.update(newest_activity=newest, woke=woke)
            cutoff = newest - member_days * 86400000 if newest is not None else None
            conductors = [r for r in mains if r['evidence'] == 'live' and str(r.get('role') or '').lower() == 'conductor']

            def number(row):
                fields = adapters[row['backend']].labels(row)
                value = fields.get('registry_n') if isinstance(fields, dict) else None
                return value if type(value) is int else -1
            newest_conductors = ({max(conductors, key=lambda r: (number(r), activity(r) or 0))['id'],
                                  max(conductors, key=lambda r: activity(r) or 0)['id']} if conductors else set())
            for row in mains:
                root = rows[tree_root(row['key'])]
                adapter, ident = adapters[root['backend']], root['id']
                fields = adapter.labels(root)
                hold = None
                if row['evidence'] != 'live' or row.get('already_archived') or root['evidence'] != 'live':
                    hold = ('R7', 'source-gone', None)
                elif adapter.live(root) or (root['backend'] == 'opencode' and adapter.live(row)):
                    hold = ('R3', 'live or waiting work', root['key'])
                elif not adapter.ended(root):
                    hold = ('R3', 'not ended on the host', root['key'])
                elif current := kept(ident):
                    hold = ('R5' if is_manager(root) else 'R3' if current[0] == 'R3' else 'R2', current[1], None)
                elif _waited_on(ident, socket_of(root), keeps['targets']):
                    hold = ('R3', 'watched by a live wait', None)
                elif fields.get('kind') == 'warm':
                    hold = ('R2', 'a parked seat base', None)
                elif fields.get('pre_pass') or ident in fork_bases:
                    hold = ('R2', 'a pre-pass or fork base the program can fork again', None)
                elif ident in newest_conductors:
                    hold = ('R2', "the program's newest Conductor", None)
                elif _named(ident, relay):
                    hold = ('R2', 'a relay series leg (a BACK resumes it)', None)
                elif 'session:' + root['key'] in pinned:
                    hold = ('R4', 'conversation is starred', 'session:' + root['key'])
                elif (last := activity(root)) is None or cutoff is None:
                    hold = ('R2', 'no activity time', None)
                elif last > cutoff:
                    hold = ('R2', f"active within {member_days:g} days of its program's newest activity", None)
                elif automatic and row.get('restored_at') is not None:
                    hold = ('R7', 'restored by hand; automatic trimming keeps it live', None)
                if hold:
                    exclude(row, *hold)
                else:
                    pending.setdefault(core, []).append(row)

        for core in sorted(all_cores):
            members = [r for r in rows.values() if r.get('program_core') == core]
            fact, entry = facts.get(core, {}), ledger.get(core)
            group = {'core': core, 'name': fact.get('name', core), 'sealed_at': (entry or {}).get('sealed_at'),
                     'eligible_at': eligible_at.get(core),
                     'seal': fact.get('seal') or (entry or {}).get('seal'), 'sealed': fact.get('sealed', False),
                     'persisted': fact.get('persisted', False), 'sessions': members, 'exclusion': None}
            groups.append(group)
            problem = None
            if not entry:
                judge_unsealed(core, group, members)
                if recheck_key:
                    group['sessions'] = [r for r in members if r['key'] in selected]
                continue
            if core not in old:
                problem = ('R2', 'Keep rule activated less than 7 days ago'
                           if keep_since and now < keep_since + 7 * 86400000
                           else f'program was sealed less than {days:g} days ago', None)
            elif not fact.get('sealed'):
                problem = ('R2', 'seal is not in force (state is not sealed)' + (
                    ': ' + fact['seal_error'] if fact.get('seal_error') else ''), None)
            elif oc_error or not status_ok:
                problem = ('R3', 'OpenCode live status is unavailable' + (': ' + oc_error if oc_error else ''), 'opencode:*')
            elif core in host_errors:
                problem = ('R3', 'Claude live membership is unavailable: ' + host_errors[core], 'claude:program:' + core)
            elif core in agy_errors:
                problem = ('R3', 'Neon live membership is unavailable: ' + agy_errors[core], 'antigravity:program:' + core)
            else:
                for row in members:
                    if row['evidence'] != 'live' or row.get('delete_with') or row.get('already_archived'):
                        continue
                    adapter = adapters[row['backend']]
                    if adapter.live(row):
                        problem = ('R3', 'program has live or waiting work', row['key'])
                        break
                    if not adapter.ended(row):
                        problem = ('R3', 'not ended on the host', row['key'])
                        break
            if problem is None:
                if standing['state'] != 'ok':
                    reason = f"★ store {standing['state']}: {standing['path']}"
                    if standing['detail']:
                        reason += f" ({standing['detail']})"
                    problem = ('R4', reason, 'star-store')
                else:
                    pin = 'program:' + core
                    if pinned.get(pin, {}).get('mark') == 'keep':
                        problem = ('R4', 'program is kept', pin)
                    elif pin in pinned:
                        problem = ('R4', 'program is starred', pin)
            if problem:
                group['exclusion'] = dict(zip(('rule', 'reason', 'blocked_by'), problem))
            for row in members:
                if problem:
                    exclude(row, *problem)
                elif is_manager(row) and (current := kept(row['id'])):
                    exclude(row, 'R5', current[1])  # only a current Manager (or an unreadable directory) stays
                elif fact.get('persisted') or fact.get('root_error'):
                    exclude(row, 'R6', '#oc-persist program' if fact.get('persisted') else 'program root unavailable: ' + fact['root_error'])
                elif row['evidence'] != 'live' or row.get('already_archived'):
                    exclude(row, 'R7', 'source-gone' if core in viable else 'live membership not enumerated')
                elif automatic and row.get('restored_at') is not None:
                    exclude(row, 'R7', 'restored by hand; automatic trimming keeps it live')
                elif row['key'] in selected:
                    verify_and_admit(row)
            if recheck_key:
                group['sessions'] = [r for r in members if r['key'] in selected]
        # R2 pass 2, programs not sealed: only a program with a candidate is read (its state, then candidates' sockets).
        states = dict(program_states or {})
        wanted = {core: [(rows[tree_root(r['key'])]['id'], socket_of(rows[tree_root(r['key'])])) for r in candidates]
                  for core, candidates in pending.items() if core not in states}
        if wanted:
            states.update(program_trim_state(wanted, workflowy_factory))
        for core, candidates in pending.items():
            state = states.get(core) or {'error': 'program state not read', 'names': [], 'sockets': {}}
            group = next(g for g in groups if g['core'] == core)
            group.update(name=state.get('name') or group['name'], persisted=bool(state.get('persisted')))
            for row in candidates:
                root = rows[tree_root(row['key'])]
                socket = socket_of(root)
                seen = state.get('sockets') or {}
                if state.get('error'):
                    exclude(row, 'R2', 'program state unreadable: ' + state['error'], 'program:' + core)
                elif state.get('persisted'):
                    exclude(row, 'R6', '#oc-persist program')
                elif _named(root['id'], state.get('names') or ()):
                    exclude(row, 'R2', "named by its program's state (root note or ConductorState)")
                elif socket and canonical(socket) in set(state.get('handles') or ()):
                    exclude(row, 'R2', "its socket is named by its program's state (root note or ConductorState)", socket)
                elif socket and socket not in seen:
                    exclude(row, 'R2', 'its socket was not read', socket)
                elif socket and seen[socket] == 'partial':
                    exclude(row, 'R2', 'its socket holds a ## PARTIAL', socket)
                elif socket and seen[socket]:
                    exclude(row, 'R2', 'its socket is ' + seen[socket], socket)
                elif row['key'] in selected:
                    verify_and_admit(row)
        for group in groups:
            # A Claude subagent goes only with its main conversation: verified when the main goes, else kept with it.
            for row in group['sessions'] if group.get('unsealed') else ():
                main = rows.get(row.get('delete_with') or '')
                if not main or row.get('rule') or row.get('eligible'):
                    continue
                if not main.get('eligible'):
                    exclude(row, main.get('rule') or 'R7', main.get('reason') or 'main Claude conversation is kept', main['key'])
                elif row['evidence'] != 'live':
                    exclude(row, 'R7', 'source-gone')
                elif row['key'] in selected:
                    verify_and_admit(row)
        freestanding = [r for r in rows.values() if not r.get('program_core') and r['key'] in selected] if loose else []

        for row in freestanding:
            # A tree (a Claude conversation with its subagents, an OpenCode root with its children, or a Neon execution)
            # is judged by its root conversation through its per-backend adapter.
            root = rows[tree_root(row['key'])]
            adapter, ident = adapters[root['backend']], root['id']
            fields = adapter.labels(root)
            hold = None
            if root['backend'] == 'claude' and loose_error:
                hold = ('R3', 'Claude live membership is unavailable: ' + loose_error, 'claude:*')
            elif root['backend'] == 'antigravity' and agy_loose_error:
                hold = ('R3', 'Neon live membership is unavailable: ' + agy_loose_error, 'antigravity:*')
            elif root['backend'] == 'opencode' and (oc_error or not status_ok):
                hold = ('R3', 'OpenCode live status is unavailable' + (': ' + oc_error if oc_error else ''), 'opencode:*')
            elif row['evidence'] != 'live' or row.get('already_archived') or root['evidence'] != 'live':
                hold = ('R7', 'source-gone', None)
            elif unclear := row.get('unclear') or root.get('unclear'):
                # Meta's ladder could not settle its owner (programs_for_opencode): unclear, never of no program.
                hold = ('R1', f'its program is unclear ({unclear})', None)
            elif current := kept(ident):
                hold = ('R5' if is_manager(root) else current[0], current[1], None)
            elif _waited_on(ident, socket_of(root), keeps['targets']):
                hold = ('R3', 'watched by a live wait', None)
            elif fields.get('kind') == 'warm':
                hold = ('R1', 'a parked seat base', None)
            elif adapter.live(root) or (root['backend'] == 'opencode' and adapter.live(row)):
                hold = ('R3', 'live or waiting work', root['key'])
            elif not adapter.ended(root):
                hold = ('R3', 'not ended on the host', root['key'])
            elif standing['state'] != 'ok':
                hold = ('R4', f"★ store {standing['state']}: {standing['path']}"
                        + (f" ({standing['detail']})" if standing['detail'] else ''), 'star-store')
            elif 'session:' + root['key'] in pinned:
                hold = ('R4', 'conversation is starred', 'session:' + root['key'])
            else:
                last = activity(root)
                if type(last) not in (int, float):
                    hold = ('R1', 'no activity time', None)
                elif last > now - free_days * 86400000:
                    hold = ('R1', f'active within the last {free_days:g} days', None)
                elif automatic and row.get('restored_at') is not None:
                    hold = ('R7', 'restored by hand; automatic trimming keeps it live', None)
            if hold:
                exclude(row, *hold)
                continue
            verify_and_admit(row)
        for row in live.values():
            if row['key'] not in selected or not row.get('eligible'):
                continue
            row['removes'] = _trim_descendants(live, row['key'])
            for key in row['removes']:
                child = rows[key]
                if not child.get('eligible'):
                    exclude(row, 'R7', f"deletion would remove a kept conversation ({child.get('rule')}: {child.get('reason')})", key)
                    break
        # A Claude child is removed only by its main conversation's forget, not
        # through a second file deleter. Do not advertise an undeliverable row.
        for row in live.values():
            if row.get('eligible') and row.get('delete_with') and not rows[row['delete_with']].get('eligible'):
                exclude(row, 'R7', 'main Claude conversation is kept', row['delete_with'])
        if not health and any(r.get('eligible') for g in groups if g.get('unsealed') for r in g['sessions']):
            try:  # the forget verb and the run-folder root, asked only once something not sealed can go
                host = host or HostConnection(host_socket())
                health = host.call('health', wait=False)
                for adapter in adapters.values():
                    adapter.health = health
            except Exception as error:
                failures.append({'source': 'host-health', 'reason': str(error)})
        offered = [r for group in groups for r in group['sessions']] + freestanding
        totals = dict.fromkeys(('opencode', 'claude_transcripts', 'claude_subagents', 'claude_runs',
                                'antigravity_runs', 'antigravity_native'), 0)
        for row in offered:
            if not row.get('eligible'):
                continue
            sizes = dict.fromkeys(totals, 0)
            try:
                sizes.update(adapters[row['backend']].bytes(row))
            except OSError as error:
                row['bytes_error'] = str(error)  # an estimate failure never prevents a plan
            row['bytes'] = sizes
            for store, size in sizes.items():
                totals[store] += size
        eligible = [r for r in offered if r.get('eligible')]
        reasons = Counter(r['rule'] for r in offered if not r.get('eligible'))
        implemented = health.get('implemented') or []
        agy_ops = health.get('antigravity_operations') or []
        forget = 'forget' in implemented
        forget_neon = 'forget_neon' in implemented
        hold_advertised = 'hold' in implemented
        host_caps = {'forget': forget, 'forget_neon': forget_neon, 'hold': hold_advertised,
                     'export_original': 'export_original' in agy_ops,
                     'antigravity_operations': list(agy_ops),
                     'state_root': health.get('state_root')}
        originals = sum(not r.get('delete_with') and adapters[r['backend']].can_forget(host_caps) for r in eligible)
        return {'created_at': now, 'trim_sealed_days': days, 'trim_enabled': settings.trim_enabled,
                'keep_rule_since': keep_since or None,
                'trim_freestanding_days': free_days, 'trim_program_idle_days': member_days, 'keeps': keeps,
                'program_states': states,
                'stars': {'state': standing['state'], 'path': standing['path']},
                'programs': groups, 'freestanding': freestanding, 'eligible': [r['key'] for r in eligible],
                'summary': {'programs': sum(any(r.get('eligible') for r in g['sessions']) for g in groups),
                    'sessions': len(eligible), 'backends': dict(Counter(r['backend'] for r in eligible)), 'bytes': totals,
                    'checks': {'managers': sum(bool(is_manager(r)) for r in eligible),
                               'unsealed_programs': sum(any(r.get('eligible') for r in g['sessions']) and not g['sealed'] for g in groups),
                               'held_units': sum('program:' + g['core'] in pinned
                                                 or any('session:' + r['key'] in pinned for r in g['sessions']) for g in groups)
                                             + len({tree_root(r['key']) for r in freestanding
                                                    if 'session:' + rows[tree_root(r['key'])]['key'] in pinned}),
                               'unverified_sessions': sum(r.get('verification') != 'ok' for r in eligible)},
                    'excluded_by_rule': dict(reasons)},
                'host': host_caps,
                'originals': {'dir': settings.originals_dir, 'files': originals},
                'program_facts': facts, 'source_failures': failures, 'metrics': json.loads(compact(vars(sources.metrics))),
                'duration_seconds': time.perf_counter() - start,
                'legacy_copies': "not measured by the archiver (OpenCode's database is not read; §5 D9)"}
    finally:
        if owned and con is not None:
            con.close()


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
    print(f"OpenCode: {summary['backends'].get('opencode', 0)} conversations; estimated {sizes['opencode']:,} bytes of message JSON (archive raw_bytes, not measured database pages).")
    print(f"Claude: {summary['backends'].get('claude', 0)} conversations; {sizes['claude_transcripts']:,} transcript bytes + {sizes['claude_subagents']:,} subagent-folder bytes + {sizes['claude_runs']:,} run-folder bytes. Host database space is not measured.")
    print(f"Neon: {summary['backends'].get('antigravity', 0)} conversations; {sizes.get('antigravity_runs', 0):,} run-folder bytes + {sizes.get('antigravity_native', 0):,} native-conversation bytes. Host database space is not measured.")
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
    if not plan['host']['forget']:
        waiting = [r['key'] for r in _trim_rows(plan).values() if r.get('eligible') and r['backend'] == 'claude']
        print(f"Claude: {len(waiting)} eligible conversations waiting for the host's `forget` verb.")
    for failure in plan['source_failures']:
        print(f"  Source unavailable — {failure['source']}: {failure['reason']}; affected conversations stay.")
    check = summary['checks']
    print(f"Check: {check['managers']} Managers · {check['unsealed_programs']} unsealed programs · {check['held_units']} held units (Keep, program ★ or session ★, informational) · {check['unverified_sessions']} unverified sessions among the eligible.")


# @beacon[
#   id=opc-history@write_trim_plan,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The sole unchanged-format plan writer: only after success and with the shipped-off plan switch enabled remove older exact-name plans beyond the newest observed count while protecting this pass's own plan. Cleanup errors append through the permanent receipt owner and never fail the write; overlaps may leave surplus until a quiescent pass.,
# ]
def write_trim_plan(plan, settings):
    """Write unchanged plan bytes/path, then optionally retain newest plan count.

    Only exact-name regular files beside archive_path are candidates. Own P is
    protected even when superseded; overlap/error surplus is not a completed
    bound. No diagnostic, permanent receipt or legacy gzip is owned here.
    """
    folder = Path(settings.archive_path).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.fromtimestamp(plan['created_at'] / 1000, timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    path = folder / f'prune-plan-{stamp}.json'
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as output:
        output.write(compact(plan) + '\n')
    if getattr(settings, 'retention_rules_enabled', False):
        keep = max(1, int(getattr(settings, 'trim_plans_keep', oc_history_settings.DEFAULTS['trim_plans_keep'])))
        try:
            with os.scandir(folder) as entries:
                plans = sorted((folder / entry.name for entry in entries
                                if TRIM_PLAN_RE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)),
                               key=lambda candidate: candidate.name)
        except OSError as error:
            history_log(f'trim plan retention: could not list {folder}: {error}', settings)
        else:
            for old in plans[:-keep]:
                if old == path:
                    continue
                try:
                    old.unlink()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    history_log(f'trim plan retention: could not remove {old.name}: {error}', settings)
    return str(path)


def _trim_rows(plan):
    return {r['key']: r for g in plan['programs'] for r in g['sessions']} | {
        r['key']: r for r in plan['freestanding']}


def _mark_pruned(con, keys):
    """Record an observed completed deletion, advancing the existing export clock."""
    changed = []
    con.execute('BEGIN IMMEDIATE')
    try:
        latest = con.execute('''SELECT max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0)))
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key''').fetchone()[0]
        at = max(now_ms(), (latest or 0) + 1)
        for key in keys:
            if con.execute('UPDATE sessions SET pruned_at=? WHERE key=? AND pruned_at IS NULL', (at, key)).rowcount:
                changed.append(key)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return changed


# @beacon[
#   id=opc-history@_mark_restored,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=For verified restored keys, durably record restored_at and clear pruned_at together, advancing archived_at beyond the export clock. Repeated completed restores write nothing; the next export heals interrupted publication.,
# ]
def _mark_restored(con, keys):
    """Record hand restoration only for verified live keys; retain it across explicit re-trims."""
    changed = []
    con.execute('BEGIN IMMEDIATE')
    try:
        # Keep the clock expression identical to _mark_pruned; lowering through
        # would otherwise leave an image saying trimmed after a successful restore.
        latest = con.execute('''SELECT max(max(s.archived_at,coalesce(s.pruned_at,0),coalesce(u.archived_at,0)))
            FROM sessions s LEFT JOIN units u ON u.unit_key=s.unit_key''').fetchone()[0]
        at = max(now_ms(), (latest or 0) + 1)
        for key in keys:
            if con.execute('UPDATE sessions SET pruned_at=NULL,restored_at=coalesce(restored_at,?),archived_at=? '
                           'WHERE key=? AND (pruned_at IS NOT NULL OR restored_at IS NULL)', (at, at, key)).rowcount:
                changed.append(key)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return changed


class OriginalUnusable(ValueError):
    """An original is damaged, or lacks material a restore needs (a HALT)."""

    def __init__(self, kind, reason):
        self.kind, self.reason = kind, reason
        super().__init__(kind + ': ' + reason)


# @beacon[
#   id=opc-history@read_original,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read a format-1 full original in r:gz only: unique regular members, exact manifest sizes/hashes and backend paths for OpenCode, Claude and Neon, then the fields/transcripts/prompt/rows needed for native restore; Claude's prompt.md is required only when the original holds its run folder. Damaged and missing stay distinct HALT reasons.,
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
        if not isinstance(manifest, dict) or manifest.get('format') != 'session-history-original' or (
                type(manifest.get('format_version')) is not int or manifest['format_version'] != 1):
            damaged('not a format-1 session-history-original')
        key, backend, ident = (manifest.get(k) for k in ('key', 'backend', 'id'))
        if backend not in ('opencode', 'claude', 'antigravity') or not isinstance(ident, str) or (
                '/' in ident or ident in ('', '.', '..') or key != backend + ':' + ident or
                path.name != key.replace(':', '-') + '.tar.gz'):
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
        if backend == 'antigravity':
            return _neon_read_original(manifest, members, mtimes, names, damaged, missing)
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
    raise ValueError('KEY must be opencode:ses_…, claude:cc-… or antigravity:agy-… (native ids also work)')


def _restore_rows(con, key, sources):
    """Missing OpenCode ancestors first, then the selected row and its History descendants."""
    rows = {r['key']: dict(r) for r in con.execute('SELECT * FROM sessions')}
    if key not in rows:
        raise ValueError('History has no row for ' + key)
    if rows[key]['backend'] in ('claude', 'antigravity'):
        return [rows[key]]
    ancestors, current = [], rows[key].get('parent_key')
    while current:
        row = rows.get(current)
        if row is None:
            raise ValueError('History has no row for ' + current)
        try:
            sources.opencode_session(row['id'])
        except oc_client.OpenCodeError as error:
            if error.status != 404:
                raise
            ancestors.append(row)
        current = row.get('parent_key')
    ordered = list(reversed(ancestors))

    def visit(parent):
        ordered.append(rows[parent])
        for child in sorted(r['key'] for r in rows.values() if r.get('parent_key') == parent):
            visit(child)
    visit(key)
    return ordered


def _original_message_settled(message):
    """OpenCode 2.0.24 transfer.ts isSettled, for reporting omissions, not dropping stored bytes."""
    if message['type'] == 'assistant':
        return 'completed' in (message.get('time') or {})
    return message['type'] not in ('shell', 'compaction') or message.get('status') != 'running'


def _restore_json_differences(original, live, path='$'):
    """All JSON paths, separating live-only fields from changed/missing original material."""
    if isinstance(original, dict) and isinstance(live, dict):
        differences = []
        for key in original.keys() | live.keys():
            child = path + '.' + key
            if key not in original:
                differences.append({'path': child, 'kind': 'live-only', 'live': live[key]})
            elif key not in live:
                differences.append({'path': child, 'kind': 'missing', 'original': original[key]})
            else:
                differences.extend(_restore_json_differences(original[key], live[key], child))
        return sorted(differences, key=lambda d: d['path'])
    if isinstance(original, list) and isinstance(live, list):
        differences = []
        if len(original) != len(live):
            differences.append({'path': path + '.length', 'kind': 'changed', 'original': len(original), 'live': len(live)})
        for index, (before, after) in enumerate(zip(original, live)):
            differences.extend(_restore_json_differences(before, after, f'{path}[{index}]'))
        return differences
    if type(original) is not type(live) or original != live:
        return [{'path': path, 'kind': 'changed', 'original': original, 'live': live}]
    return []


def _restore_opencode(original, sources, item):
    """One import route, then the same field-by-field verification for imports and existing ids."""
    info, messages = original['info'], original['messages']
    imported = False
    try:
        live = sources.opencode_session(info['id'])
    except oc_client.OpenCodeError as error:
        if error.status != 404:
            raise
        status, answer = oc_client.oc_import_session(info, messages, info['location']['directory'])
        if status >= 400 and status != 409:
            item['detail'] = f'OpenCode import HTTP {status}: ' + json.dumps(answer, ensure_ascii=True, separators=(',', ':'))
            item['import_error'] = {'status': status, 'body': answer}
            return []
        imported = status != 409
        live = sources.opencode_session(info['id'])
    live_messages = sources.opencode_messages(info['id'])
    expected = [m for m in messages if _original_message_settled(m)]
    item['not_imported'] = [m['id'] for m in messages if not _original_message_settled(m)]
    differences = _restore_json_differences(info, live, '$.info')
    item['differences'].extend(differences)
    conflicts = [{'path': '$.info.' + field, 'kind': 'changed', 'original': info.get(field), 'live': live.get(field)}
                 for field in ('id', 'parentID') if info.get(field) != live.get(field)]
    original_ids, live_ids = [m['id'] for m in expected], [m['id'] for m in live_messages]
    if live_ids[:len(original_ids)] != original_ids:
        conflicts.append({'path': '$.messages.ids', 'kind': 'changed', 'original': original_ids,
                          'live': live_ids[:len(original_ids)]})
    by_id = {m['id']: m for m in live_messages}
    for index, message in enumerate(expected):
        if message['id'] in by_id:
            delta = _restore_json_differences(message, by_id[message['id']], f'$.messages[{index}]')
            item['differences'].extend(delta)
            conflicts.extend(d for d in delta if d['kind'] != 'live-only')
    if conflicts:
        item['outcome'] = 'conflict'
        item['detail'] = 'live conversation differs from the original; existing data was not changed'
        item['conflicts'] = conflicts
        return []
    item['outcome'] = 'restored' if imported else 'already-restored'
    return [item['key']]


def _restore_file_matches(path, data, transcript):
    """Absent, equal/grown or conflict; planning never changes a target."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        return 'absent'
    except IsADirectoryError:
        return 'conflict'
    if hashlib.sha256(current).digest() == hashlib.sha256(data).digest() or transcript and current.startswith(data):
        return 'equal'
    return 'conflict'


def _restore_private_dirs(folder):
    """Every newly created directory is 0700; existing directories are never chmodded."""
    absent, current = [], folder
    while not current.exists():
        absent.append(current)
        current = current.parent
    for path in reversed(absent):
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            if not path.is_dir():
                raise


def _restore_link_file(path, data, mtime_ns, transcript):
    """Publish one complete 0600 file by no-replace link; a second run's winner is re-planned."""
    _restore_private_dirs(path.parent)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o600)
            os.utime(out.fileno(), ns=(mtime_ns, mtime_ns))
            os.fsync(out.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            if _restore_file_matches(path, data, transcript) != 'equal':
                return 'conflict'
            return 'equal'
        return 'written'
    finally:
        os.unlink(temp)


def _restore_claude(original, sources, host, item):
    """Plan all targets before writing; host reactivation precedes History's trim-guard release. A restore is an
    explicit control (§10.3): its host reads and `reinstate` wait out a restart, and an uncertain reinstate reply is
    reported, never retried or replaced.

    An original without its run folder (gone before the trim) restores the transcript and its subagent folder and
    reinstates the record without a run folder, as the host already holds such records; the outcome says that the
    host cannot resume or fork it, because its launch prompt went with the folder."""
    if host is None:
        from oc_backend import HostConnection, host_socket
        host = HostConnection(host_socket())
    health = host.call('health', wait=True)          # the restore's own capability/state-root read: required
    manifest, record = original['manifest'], original['record']
    try:
        state = host.call('state', execution_id=manifest['id'], wait=True)
    except Exception as error:
        from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
        if error_code(error) != EXECUTION_NOT_FOUND or getattr(error, 'lost', False):
            raise
        state = None
    if state and state.get('archived') and state.get('forget_pending'):
        item.update(outcome='forget-pending', detail="forget is still removing this conversation's files; restore again when it is done")
        return []
    plans, transcript_path = [], None
    for name, data in original['members'].items():
        if name in ('manifest.json', 'host-record.json'):
            continue
        parts = name.split('/')
        target = (sources.projects.joinpath(*parts[1:]) if parts[0] == 'projects' else
                  Path(health['state_root']).joinpath(*parts[1:]))
        witness = original['transcripts'].get(name)
        transcript = name.startswith('projects/') and name.endswith('.jsonl')
        mtime = witness['mtime_ns'] if witness is not None else int(original['mtimes'][name] * 1000000000)
        plans.append((target, data, mtime, transcript))
        if parts[0] == 'projects' and len(parts) == 3 and parts[2] == record['native_uuid'] + '.jsonl':
            transcript_path = str(target)
    for target, data, _, transcript in plans:
        if _restore_file_matches(target, data, transcript) == 'conflict':
            item.update(outcome='conflict', detail='existing target differs; nothing written: ' + str(target))
            return []
    written = []
    for target, data, mtime, transcript in plans:
        if _restore_file_matches(target, data, transcript) == 'equal':
            continue
        status = _restore_link_file(target, data, mtime, transcript)
        if status == 'conflict':
            item.update(outcome='conflict', detail='a target appeared with differing bytes: ' + str(target), files_written=written)
            return []
        if status == 'written':
            written.append(str(target))
    for target, data, _, transcript in plans:
        if _restore_file_matches(target, data, transcript) != 'equal':
            item.update(outcome='conflict', detail='target changed after writing: ' + str(target), files_written=written)
            return []
    item['files_written'] = written
    item['cwd'] = record['cwd']
    if 'reinstate' not in health.get('implemented', []):
        item.update(outcome='waiting-for-host-restart', detail=(
            f"files are back; claude --resume {record['native_uuid']} from {record['cwd']} works natively now; "
            "the Claude host needs the Manager's guarded restart; then run the same command again"))
        return []
    answer = None
    if state is None or state.get('archived'):
        answer = host.call('reinstate', execution_id=manifest['id'], record=record, transcript_path=transcript_path,
                           wait=True)
        item['host'] = answer
    state = host.call('state', execution_id=manifest['id'], wait=True)
    expected_run = str(Path(health['state_root']) / record['native_uuid'] / Path(record['run_dir']).name) if record.get('run_dir') else None
    if state.get('archived') or state.get('forget_pending') or state.get('run_dir') != expected_run or (
            transcript_path is not None and state.get('native_transcript_path_expected') != transcript_path):
        item['detail'] = 'files are back; host state did not verify the lifted record and restored paths; run the same command again'
        return []
    item['outcome'] = 'restored' if written or answer and answer.get('reinstated') else 'already-restored'
    if not original.get('run_folder', True):
        item.update(run_folder=False, detail=(
            f"restored without its run folder (gone before it was trimmed): the transcript is back, readable as live, and "
            f"there for a native claude --resume {record['native_uuid']} from {record['cwd']}; the Claude host cannot "
            "resume or fork it, since its launch prompt went with the run folder: start a fresh seat for new work"))
    return list(manifest['witnesses'])


# @beacon[
#   id=opc-history@restore,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Restore OpenCode, Claude or Neon by permanent History key through per-backend trim adapters, shared original_path and a verified read-only original; Neon puts run and native files back without replacement and calls paged reinstate (N1.3). Native control semantics stay unchanged, host reads/reinstate wait out restarts, and verified keys alone reconcile trim marks and heal exports. Completed no-ops report already-restored; no replacement or rollback.,
# ]
def restore(con, settings, key, *, sources=None, host=None):
    """Parent-first native restore; reconcile or healing its image is restored, a completed re-run is not.

    Publication recovery changes only the outcome label, never the writer rule or native data.
    """
    sources = sources or Sources()
    adapters = _trim_adapters(sources=sources, host=host)
    result = {'key': key, 'conversations': [], 'history_cleared': [], 'exports': {'exported': [], 'failures': []}}
    try:
        key = result['key'] = _restore_key(key)
        rows = _restore_rows(con, key, sources)
    except Exception as error:
        rows = []
        result['conversations'].append({'key': key, 'backend': key.split(':')[0], 'outcome': 'failed',
            'original': None, 'detail': str(error), 'differences': [], 'not_imported': []})
    verified_keys = []
    for row in rows:
        path = original_path(settings, row)
        item = {'key': row['key'], 'backend': row['backend'], 'outcome': 'failed', 'original': str(path),
                'detail': '', 'differences': [], 'not_imported': []}
        result['conversations'].append(item)
        try:
            original = read_original(path)
            verified_keys.extend(adapters[row['backend']].restore(original, sources, host, item))
        except Exception as error:
            item['detail'] = str(error) + '; any completed native writes remain; run the same command again'
            if isinstance(error, OriginalUnusable):
                item['original_verdict'] = error.kind
        if item['outcome'] not in ('restored', 'already-restored'):
            break
    if verified_keys:
        try:
            result['history_cleared'] = _mark_restored(con, verified_keys)
            completed = set(result['history_cleared'])
            # Also heals H-1, a previous run stopped after reconcile but before export.
            result['exports'] = export_archive(con, settings)
            published = {image['period'] for image in result['exports']['exported']}
            if published:
                for verified_key in verified_keys:
                    row = con.execute('SELECT created_at FROM sessions WHERE key=?', (verified_key,)).fetchone()
                    if row is not None and period_for(row['created_at'], settings.export_grain) in published:
                        completed.add(verified_key)
            for item in result['conversations']:
                if item['outcome'] == 'already-restored' and (item['key'] in completed or (
                        item['backend'] == 'claude' and any(key.startswith(item['key'] + '/') for key in completed))):
                    item['outcome'] = 'restored'
        except Exception as error:
            result['conversations'][-1].update(outcome='failed', detail='native data is back; History reconcile/publication: ' + str(error))
    for item in result['conversations']:
        history_log('restore ' + compact(item), settings)
    return result


def _print_restore(result):
    for item in result['conversations']:
        label = {'already-restored': 'already restored',
                 'waiting-for-host-restart': "waiting for the Claude host's restart:"}.get(item['outcome'], item['outcome'])
        print(label + ' ' + item['key'] + (': ' + item['detail'] if item['detail'] else ''))
    print(compact(result))


def _moved_since_verified(con, sources, rows, removed):
    """The first OpenCode member of ``removed`` whose time.updated, read again now, is no longer the one its stored
    witness holds (the witness the final verification just matched), else None. Children first and the root last, as
    ``removed`` runs, so the root's read is the one nearest its DELETE. A read that fails proves no move: the DELETE
    then reports for itself, as before. Ledger CF-01 as CF-04 corrects it: this narrows the window to the moment
    between this read and the DELETE; OpenCode's Session.remove deletes unconditionally, so it cannot close it."""
    for member in removed:
        row = rows.get(member) or {}
        stored = con.execute('SELECT witness FROM sessions WHERE key=?', (member,)).fetchone()
        if row.get('backend') != 'opencode' or not stored or not stored[0]:
            continue
        try:
            judged = json.loads(stored[0]).get('time_updated')
            info = sources.opencode_session(row['id'])
        except Exception:  # noqa: BLE001 — unread proves nothing; the DELETE's own answer stands, as before
            continue
        if ((info or {}).get('time') or {}).get('updated') != judged:
            return member
    return None


# @beacon[
#   id=opc-history@prune,
#   slice_labels=opc-history,opc-stores,
#   kind=ast,
#   comment=The ONE trim executor for prune/sweep/sessions across Claude, OpenCode and Neon: serialize maintenance, not captures. Lock each removal closure through fresh verification, originals, deletion/forget (Claude and Neon route to Host.forget passing History's typed decider('history', 'trim:<plan id>') when hold is advertised; Neon observes tombstone card forgotten without pending) and stamping; reread OpenCode time.updated just before DELETE. The delete is a backend branch here and not an adapter method. Pack a program's bookkeeping after all its conversations are observed trimmed.,
# ]
def prune(con=None, settings=None, *, sources=None, host=None, workflowy_factory=None, pins=None,
          older_than_days=None, dry_run=False, print_report=True, programs=None, automatic=False):
    """Execute the one plan and pack fully trimmed programs, or write only its dry run. No confirmation or cap.

    Claude and Neon completion are observed once after forget (Claude: state shows archived without
    forget_pending; Neon: card shows forgotten without pending); an unfinished background job stays
    pending and the next run observes its tombstone again. Accepting a job is never recorded as a
    completed deletion (L-04). Explicit forget waits before connect; observations do not inherit that
    required wait.
    The same Library star store is passed to every per-action recheck, which
    reads fresh standing and skips if the star list broke after planning.
    automatic is set only by sweep; explicit commands may trim restored rows.
    Maintenance admission never excludes captures. Publication locks cover each
    action's entire planned removal closure, from the fresh recheck through
    originals and deletion; a closure enlarged since planning is not deleted.
    Captures try these locks without waiting and continue unrelated keys. The
    same R7 gate runs again after originals, so a source observed changing by a
    deferred capture is not deleted under the original's earlier witness.
    History's locks exclude archive publication, not native source writers.
    Ended/idle eligibility and fresh witnesses retain the existing live-source
    race boundary: no History lock can atomically stop a backend resuming after
    the final witness check.
    Just before each OpenCode DELETE, every OpenCode session it removes has its
    time.updated read again (_moved_since_verified); one that moved since the
    final witness check is kept, skipped, never deleted (Ledger CF-01). This
    only narrows the window, to the moment between that read and the DELETE:
    OpenCode's Session.remove takes the id alone and deletes unconditionally,
    so nothing History does can close it (CF-04). A re-read that fails leaves
    the DELETE to report for itself, as before.
    """
    from oc_backend import HostConnection, host_socket
    from oc_sessions import _delete
    settings = settings or oc_history_settings.load()
    sources, host = sources or Sources(), host or HostConnection(host_socket())
    pins = SessionPins(settings.mark_path('stars'), settings.mark_lock('stars')) if pins is None else pins
    run_lock = ExitStack()   # serialize trim executors; capture has separate admission and per-key publication
    if not dry_run:
        run_lock.enter_context(history_lock(settings, 'prune', wait_seconds=HISTORY_LOCK_WAIT_SECONDS))
    owned = con is None
    try:
        if owned:
            if not dry_run:
                seed_missing(settings)  # history prune and sessions --prune: never trim against an empty new archive
            con = open_archive(settings.archive_path, readonly=dry_run)
        exports = ExportIndex(settings)  # signatures rechecked by verified; never a cached ok
        relay_cache = {}  # only extraction is reused; every recheck rereads every relay state file
        plan = trim_plan(con=con, settings=settings, sources=sources, host=host,
                         workflowy_factory=workflowy_factory, pins=pins, older_than_days=older_than_days,
                         exports=exports, programs=programs, automatic=automatic, relay_cache=relay_cache)
        path = write_trim_plan(plan, settings)
        result = {'plan': plan, 'plan_path': path, 'deleted': [], 'skipped': [], 'pending': [],
                  'waiting': [], 'failures': [], 'originals': [],
                  'pruned_at_policy': 'OpenCode: DELETE returned; Claude: state by id shows archived and no forget_pending; Neon: card by id shows forgotten without pending (this run or the next)',
                  'exports': {'exported': [], 'failures': []}}
        if print_report:
            print_trim_plan(plan, dry_run=dry_run)
            print('Every conversation and exclusion: ' + path)
        if dry_run:
            return result
        rows, blocked = _trim_rows(plan), {}
        adapters = _trim_adapters(sources=sources, host=host, health={
            'implemented': (['forget'] if plan['host'].get('forget') else [])
                           + (['forget_neon'] if plan['host'].get('forget_neon') else []),
            'antigravity_operations': plan['host'].get('antigravity_operations') or [],
            'state_root': plan['host'].get('state_root'),
        })

        def skip(key, reason, failing=None):
            failing = failing or key
            result['skipped'].append({'key': key, 'reason': reason, 'blocked_by': failing})
            current, seen = key, set()
            while current and current not in seen:
                seen.add(current)
                blocked[current] = {'reason': reason, 'blocked_by': failing}
                current = rows.get(current, {}).get('parent_key')

        def observe(row, removed):
            if not adapters[row['backend']].observe(row):
                return False
            result['deleted'].extend(_mark_pruned(con, removed))
            return True

        # A previous run may have returned while forget was still working.
        # Only a completed tombstone, freshly observed by exact id, closes it.
        for row in rows.values():
            if row['backend'] in ('claude', 'antigravity') and not row.get('delete_with') and row.get('already_archived') and row.get('pruned_at') is None:
                try:
                    removed = _trim_descendants({key: dict(r) for key, r in rows.items() if r['backend'] == row['backend']}, row['key'])
                    with history_session_locks(settings, removed, 'prune', wait_seconds=HISTORY_LOCK_WAIT_SECONDS):
                        if not observe(row, removed):
                            result['pending'].append({'key': row['key'], 'reason': 'forget is still pending'})
                except Exception as error:
                    result['failures'].append({'key': row['key'], 'reason': str(error)})
        order, seen = [], set()
        for key in plan['eligible']:
            for member in _trim_descendants(rows, key):
                if member in plan['eligible'] and member not in seen:
                    seen.add(member)
                    order.append(member)
        for key in order:
            row = rows[key]
            if row.get('delete_with'):
                continue
            if key in blocked:
                skip(key, **{'reason': blocked[key]['reason'], 'failing': blocked[key]['blocked_by']})
                continue
            if not adapters[row['backend']].can_forget(plan['host']):
                verb = 'forget_neon' if row['backend'] == 'antigravity' else 'forget'
                result['waiting'].extend({'key': member, 'reason': f"waiting for the host's `{verb}` verb"}
                    for member in _trim_descendants(rows, key) if member in plan['eligible'])
                continue
            try:
                locked = set(_trim_descendants(rows, key))
                with history_session_locks(settings, locked, 'prune', wait_seconds=HISTORY_LOCK_WAIT_SECONDS):
                    fresh = trim_plan(con=con, settings=settings, sources=sources, host=host, pins=pins,
                                      older_than_days=older_than_days, program_facts=plan['program_facts'],
                                      recheck_key=key, exports=exports, automatic=automatic,
                                      keeps=plan.get('keeps'), program_states=plan.get('program_states'),
                                      relay_cache=relay_cache)
                    current = _trim_rows(fresh)
                    rows.update(current)
                    decision = current.get(key, {})
                    if not decision.get('eligible'):
                        skip(key, decision.get('reason', 'source-gone'), decision.get('blocked_by'))
                        continue
                    removed = decision['removes']
                    if unlocked := set(removed) - locked:
                        skip(key, 'removal closure changed since planning', sorted(unlocked)[0])
                        continue
                    try:
                        result['originals'].extend(write_originals(con, settings, decision, removed, sources=sources,
                                                                   host=host, state_root=plan['host'].get('state_root')))
                    except OriginalChanged as error:
                        skip(key, str(error))
                        continue
                    except Exception as error:
                        result['failures'].append({'key': key, 'reason': 'full original not written: ' + str(error)})
                        skip(key, 'full original not written: ' + str(error))
                        continue
                    # A capture can now observe live changes while an original
                    # is being made. Its publication is deferred, not that live
                    # observation: re-use R7 immediately before deleting.
                    changed = False
                    for member in removed:
                        ok, reason = verified(member, con=con, settings=settings, sources=sources, exports=exports)
                        if not ok:
                            skip(key, reason, member)
                            changed = True
                            break
                    if changed:
                        continue
                    if row['backend'] == 'opencode':
                        if moved := _moved_since_verified(con, sources, rows, removed):
                            skip(key, 'updated since its final verification (time.updated re-read just before '
                                      'the DELETE): kept', moved)
                            continue
                        done, failed = _delete([row['id']])
                        if failed or not done:
                            result['failures'].append({'key': key, 'reason': 'OpenCode DELETE failed'})
                            skip(key, 'OpenCode DELETE failed')
                        else:
                            result['deleted'].extend(_mark_pruned(con, removed))
                    else:
                        try:
                            forget_kwargs = {}
                            if plan.get('host', {}).get('hold'):
                                from session_card import decider as card_decider
                                forget_kwargs['decider'] = card_decider('history', f'trim:{Path(path).stem}')
                            answer = host.call('forget', execution_ids=[row['id']], wait=True, **forget_kwargs)   # an explicit control
                        except Exception as error:
                            from claude_headless.errors import UNKNOWN_METHOD, error_code
                            if error_code(error) != UNKNOWN_METHOD or getattr(error, 'lost', False):
                                raise
                            if row['backend'] == 'antigravity':
                                plan['host']['forget_neon'] = False
                                result['waiting'].append({'key': key, 'reason': "waiting for the host's `forget_neon` verb"})
                            else:
                                plan['host']['forget'] = False
                                result['waiting'].append({'key': key, 'reason': "waiting for the host's `forget` verb"})
                            continue
                        refusal = next((r for r in answer.get('skipped', []) if r['id'] == row['id']), None)
                        if refusal:
                            skip(key, refusal['reason'])  # not-ended/unknown/already-archived are skips, not failures
                        elif row['id'] in answer.get('accepted', []):
                            if not observe(row, removed):
                                result['pending'].append({'key': key, 'job': answer.get('job'), 'reason': 'forget accepted; completion not yet observed'})
                        else:
                            skip(key, 'forget did not accept this id')
            except HistoryBusy as error:
                skip(key, str(error))
            except Exception as error:
                result['failures'].append({'key': key, 'reason': str(error)})
                skip(key, str(error))
        # The existing publisher also heals an earlier run interrupted after
        # pruned_at committed. It owns the format and atomic replacement.
        if con is not None:
            result['exports'] = export_archive(con, settings)
            result['failures'].extend({'source': 'export', **failure} for failure in result['exports']['failures'])
            from conductor_bookkeeping import pack_finished
            deleted = set(result['deleted'])
            for group in plan['programs']:
                core, members = group['core'], group['sessions']
                if members and all(row['key'] in deleted or row.get('pruned_at') is not None for row in members) and not con.execute(
                        'SELECT 1 FROM sessions WHERE program_core=? AND pruned_at IS NULL LIMIT 1', (core,)).fetchone():
                    try:
                        packed = pack_finished(program=f'[ap:{core}]', trimmed=True, library_directory=settings.library_dir)
                        result.setdefault('bookkeeping', {})[core] = packed
                        if not packed['ok']:
                            result['failures'].append({'source': 'bookkeeping', 'core': core, 'reason': packed['error']})
                    except Exception as error:
                        result['failures'].append({'source': 'bookkeeping', 'core': core, 'reason': str(error)})
        history_log('prune ' + compact({k: v for k, v in result.items() if k != 'plan'}), settings)
        if print_report:
            print(f"Trim result: {len(result['deleted'])} conversations deleted; {len(result['skipped'])} skipped; {len(result['pending'])} forgotten on the host, recorded on the next run; {len(result['waiting'])} waiting for forget; {len(result['failures'])} failures.")
            print(f"Full originals: {len(result['originals'])} files written and read back ({sum(o['bytes'] for o in result['originals']):,} bytes) in {plan['originals']['dir']}.")
            for item in result['skipped']:
                print(f"  Kept {item['key']}: {item['reason']} (because of {item['blocked_by']}).")
        return result
    finally:
        if owned and con is not None:
            con.close()
        run_lock.close()


# @beacon[
#   id=opc-history@rebuild,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Rebuild from backups alone: verify canonical body hashes, recover counts from turns arrays and retain newest session/unit images across periods, each with the compact-copy facts that followed it (hash-checked; an old backup has none); restore the period inventory including empty images so later exports still heal them. Required meta is initialized and a complete temporary database replaces the target, or (replace=False, the missing-archive seed) is linked in only while no archive exists.,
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
                        compressed = zlib.compress(raw, 6)
                        value['turns'], value['body_bytes'] = len(turns), len(compressed)
                        _upsert(con, 'sessions', SESSION_COLUMNS, value)
                        _upsert(con, 'bodies', ('key', 'codec', 'body'),
                                {'key': value['key'], 'codec': 'zlib-json', 'body': compressed})
                        con.execute('DELETE FROM facts WHERE key=?', (value['key'],))   # an older image's copy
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
#   comment=oc.sh history junk feature-detects the host forget verb, starts exact empty-sid row cleanup and prints the six health progress fields until complete or interrupted; its capability read and admission wait out a host restart (§10.3) while progress stays fast; an older host gets one Manager-restart line, never a restart or a fallback deletion.,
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
    verbs.add_parser('sweep', help='archive changed idle conversations and publish backups in the background')
    verbs.add_parser('capture', help='copy every conversation changed since its last capture, open ones included '
                                     '(the 15-minute timer; no images, seals or trimming)')
    install = verbs.add_parser('install-capture', help='install and enable the capture, daily sweep and census system timers')
    install.add_argument('--dry-run', action='store_true', help='compare unit files without installing or enabling')
    verbs.add_parser('junk', help='remove the Claude host empty-sid row residue; monitor background progress')
    trim = verbs.add_parser('prune', help='trim verified sealed-program history (the Manager acts on Dan\'s word)')
    trim.add_argument('--dry-run', action='store_true', help='report only; JSON beside the archive')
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
#   comment=History dispatch: install-capture installs the capture, sweep and census pairs without opening History; status separates timer and capture health and shows Keep activation and trim records. Capture has independent admission and defers only publication-locked keys. Sweep/prune serialize maintenance, publish daily trim health and retain full-result exit truth; writers seed missing History from backups.,
# ]
def main(argv=None):
    """Dispatch App-independent capture and daily maintenance, with Keep and trim status."""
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
    if args.verb == 'prune':
        try:
            return int(bool(prune(settings=settings, dry_run=args.dry_run)['failures']))
        except HistoryBusy as busy:
            print(f'history prune: {busy}; nothing was trimmed: run the same command again', flush=True)
            return 1
    if args.verb == 'status':
        report = status(settings)
        report['capture_timer'] = history_capture_units.timer_status()
        print(compact(report))
        return 0
    if args.verb == 'rebuild':
        print(compact(rebuild(args.from_exports, args.to)))
        return 0
    if args.verb == 'restore':
        con = None
        try:
            seed_missing(settings)
            con = open_archive(settings.archive_path)
            result = restore(con, settings, args.key)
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
