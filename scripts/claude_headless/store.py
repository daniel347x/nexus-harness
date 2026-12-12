"""Append-only bytes + FULL-synchronous SQLite index/projections, private to the host."""
import base64
from collections import deque
from contextlib import ExitStack, contextmanager
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid

from . import agy_control, agy_reads, host_enums
from .agy_reads import ORDER_BATCH
from .errors import EVENT_NOT_RETAINED, RAW_UNAVAILABLE, coded, error_code
from .lexical import parse_record
from .wire import member_raw


FORGET_TABLES = ('events', 'receipts', 'controls', 'escalations', 'workflowy_invocations', 'recoveries', 'results',
                 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents',
                 'stream_ends', 'task_inputs', 'working_store')
JUNK_TABLES = ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')
LEGACY_CHILD_TABLES = ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')
# Neon forget preserves the typed session tombstone and versions, not control evidence or byte indexes.
NEON_FORGET_TABLES = ('agy_sends', 'agy_sources', 'agy_delivery', 'agy_live', 'agy_events', 'agy_event_order')
# N2 piece 2 (P4 rev 2.7 §12): observations sit under sid='' and name their owner session; a forget deletes them by
# owner ('cc-' + sid, as observations.py stores it) through this partial expression index. The json_valid guard keeps
# a body another writer stored unreadable insertable (the agenda reads such a row as owing nothing), where a bare
# json_extract index would refuse the write; every query names this exact expression so the index serves it.
OBSERVATION_OWNER = "(CASE WHEN json_valid(body) THEN json_extract(body,'$.owner.session') END)"
# N2 piece 1 (P4 rev 2.7 §12): the 12-07 01:13Z restart's sequence floor, per store identity. Its start receipt
# (host-start-receipt.json, operation 6fb025bc, host pid 755362) names no floor; the store does: that host's first
# event is seq 107408740 (generation_adopted, 01:13:32.79Z, after the transition's SIGTERM of the old host at
# 01:13:31.42Z), and the old host's last retained event is 107408718 (read on the 20261207T0520Z-6h-host copy).
# observation_inventoried rows below it were written before 861d5ca1 (written only on change) was loaded. A store this
# map does not name has no floor, and the slice does nothing there.
INVENTORY_DUPLICATES_FLOOR = {'41da7651e0a0464890ff145693434c94': 107408740}
INVENTORY_DUPLICATES_RANGE = 250  # events rows one downward range reads (one range per maintenance tick)
INVENTORY_DUPLICATES_SEEN = 'inventory_duplicates_seen'  # the walk's side table; dropped when the walk ends
RECOVERY_KEEP_SECONDS = 7 * 86400  # finished observer reports expire seven days after their last write
HOST_WAL_LIMIT = 64 * 1024 * 1024  # host.sqlite3's PRAGMA journal_size_limit (Desk-344)


def _validate_request_ref(ref):
    if not isinstance(ref, dict):
        raise ValueError('request_ref must be a dict')
    cursor, path, sha = ref.get('cursor'), ref.get('path'), ref.get('sha256')
    if not isinstance(cursor, str) or not cursor:
        raise ValueError('request_ref.cursor must be a nonempty string')
    if not isinstance(path, (list, tuple)) or not path:
        raise ValueError('request_ref.path must be a nonempty sequence')
    for step in path:
        if not (type(step) is str or (type(step) is int and step >= 0)):
            raise ValueError('request_ref.path components must be string keys or nonnegative integer indices')
    if not isinstance(sha, str) or len(sha) != 64:
        raise ValueError('request_ref.sha256 must be a 64-character hex digest')
    return {'cursor': cursor, 'path': list(path), 'sha256': sha}


def _walk_lexical_path(text, root, path):
    node = root
    for step in path:
        if type(step) is str:
            if node.kind != 'object':
                raise ValueError('expected JSON object along request_ref path')
            members = node.members()
            if step not in members:
                raise KeyError(step)
            node = members[step]
        elif type(step) is int and step >= 0:
            if node.kind != 'array' or step >= len(node.children):
                raise IndexError(step)
            node = node.children[step]
        else:
            raise ValueError('invalid request_ref path component')
    return text[node.start:node.end]


def _strip_incident_request_raw(detail):
    if not isinstance(detail, dict):
        return {}
    cleaned = copy.deepcopy(detail)
    if isinstance(cleaned.get('request_ref'), dict):
        cleaned.pop('request_raw', None)
    return cleaned


def encode_incident(original, cursor, current=None):
    """Pure v2 incident encoder: flat SQL routing root fields + immutable _event + one immutable detail."""
    if not isinstance(original, dict):
        raise ValueError('original incident must be a dict')
    detail = _strip_incident_request_raw(original.get('detail'))
    event_meta = {k: copy.deepcopy(v) for k, v in original.items()
                  if k not in ('detail', 'cursor', 'storage_version', '_event')}
    base = copy.deepcopy(current) if isinstance(current, dict) else copy.deepcopy(original)
    base.pop('_event', None)
    base['storage_version'] = 2
    base['_event'] = event_meta
    base['detail'] = detail
    if cursor is not None:
        base['cursor'] = cursor
    return base


def decode_incident(stored, *, view='current', cursor=None, request_raw=None):
    """Pure v1/v2 incident decoder; zero raw reads unless verified request_raw is passed by the caller."""
    if not isinstance(stored, dict):
        raise ValueError('stored incident must be a dict')
    if view not in ('current', 'original'):
        raise ValueError('incident view must be current or original')
    if stored.get('storage_version') == 2:
        if view == 'original':
            out = copy.deepcopy(stored.get('_event') or {})
            out['detail'] = copy.deepcopy(stored.get('detail') or {})
            eff_cursor = cursor if cursor is not None else stored.get('cursor')
            if eff_cursor is not None:
                out['cursor'] = eff_cursor
        else:
            out = {k: copy.deepcopy(v) for k, v in stored.items() if k not in ('storage_version', '_event')}
            if cursor is not None and 'cursor' not in out:
                out['cursor'] = cursor
    else:
        out = copy.deepcopy(stored)
        if cursor is not None and 'cursor' not in out:
            out['cursor'] = cursor
    if request_raw is not None:
        out['detail'] = dict(out.get('detail') or {})
        out['detail']['request_raw'] = request_raw
    return out


def _default_working_store():
    return {
        'schema': 1,
        'revision': 0,
        'retired_through': 0,
        'reason': None,
        'complete': {'rows': True, 'activity': True, 'inputs': True, 'incidents': True, 'raw_events': True},
        'counters': {
            'events_removed': 0, 'deltas_removed': 0, 'thinking_coalesced': 0,
            'stops_marked': 0, 'legacy_deleted': 0, 'parts_removed': 0, 'parts_rewritten': 0,
        },
        'continuations': {'stream': None, 'parts': None, 'legacy': None},
        'in_progress': None,
        'limitations': {},
    }


def _default_global_working_store():
    return {
        'schema': 1,
        'revision': 0,
        'compacted_through': 0,
        'forgotten_through': 0,
        'counters': {
            'events_removed': 0, 'deltas_removed': 0, 'thinking_coalesced': 0,
            'stops_marked': 0, 'legacy_deleted': 0, 'parts_removed': 0, 'parts_rewritten': 0,
        },
        'limitations': {},
    }


def _stream_retired(ws, origin_seq):
    """True when origin_seq is already recorded as completed in ws['continuations']['stream']."""
    if not isinstance(ws, dict) or type(origin_seq) is not int or origin_seq <= 0:
        return False
    cont = (ws.get('continuations') or {}).get('stream')
    if not isinstance(cont, dict):
        return False
    through = cont.get('through')
    if type(through) is int and origin_seq <= through:
        return True
    origins = cont.get('origins')
    return isinstance(origins, list) and origin_seq in origins


def _mark_stream_retired(ws, origin_seq):
    """Record a completed stream origin_seq in ws['continuations']['stream']; returns True if changed."""
    if type(origin_seq) is not int or origin_seq <= 0:
        return False
    conts = ws.setdefault('continuations', {'stream': None, 'parts': None, 'legacy': None})
    st = conts.get('stream')
    if not isinstance(st, dict):
        st = {'through': 0, 'origins': []}
        conts['stream'] = st
    through = int(st.get('through', 0) or 0)
    if origin_seq <= through:
        return False
    origins = [int(x) for x in (st.get('origins') or ()) if type(x) is int and x > through]
    if origin_seq in origins:
        st['through'] = through
        st['origins'] = sorted(set(origins))
        return False
    origins.append(origin_seq)
    st['through'] = through
    st['origins'] = sorted(set(origins))
    return True


def _compact_stream_retired(ws, floor):
    """Fold retired origin_seqs <= floor into the contiguous 'through' watermark; returns True if changed."""
    if type(floor) is not int or floor <= 0 or not isinstance(ws, dict):
        return False
    conts = ws.get('continuations')
    if not isinstance(conts, dict) or not isinstance(conts.get('stream'), dict):
        return False
    st = conts['stream']
    old_through = int(st.get('through', 0) or 0)
    new_through = max(old_through, floor)
    old_origins = st.get('origins') or []
    new_origins = sorted({int(x) for x in old_origins if type(x) is int and x > new_through})
    if new_through == old_through and len(new_origins) == len(old_origins):
        return False
    st['through'] = new_through
    st['origins'] = new_origins
    return True


def _stream_limited(ws, origin, row_epoch, scan_bound):
    """True when origin already recorded an unavailable limitation for the same row_epoch and scan_bound."""
    if not isinstance(ws, dict):
        return False
    lim = (ws.get('limitations') or {}).get(origin)
    if not isinstance(lim, dict):
        return False
    return (lim.get('row_epoch') == str(row_epoch or '')
            and lim.get('scan_bound') == int(scan_bound))


def _parse_parts_cursor(raw):
    """Decode persisted [sid, origin, after_part] cursor (JSON string or list/tuple) or None."""
    if raw is None or raw == '':
        return None
    val = raw
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
        except ValueError:
            return None
    if (isinstance(val, (list, tuple)) and len(val) == 3
            and isinstance(val[0], str) and isinstance(val[1], str)
            and (val[2] is None or type(val[2]) is int)):
        return (val[0], val[1], val[2])
    return None


_CANDIDATE_END_OF_SID = (1 << 63) - 1
_CANDIDATE_SET_BATCH = 64


def _parse_candidate_after(after):
    """Validate and normalize a [sid, changed, ordinal, origin] candidate-discovery key (or None)."""
    if after is None:
        return None
    if (not isinstance(after, (list, tuple)) or len(after) != 4
            or not isinstance(after[0], str) or type(after[1]) is not int
            or type(after[2]) is not int or not isinstance(after[3], str)):
        raise ValueError('after must be [sid, changed, ordinal, origin]')
    return (after[0], after[1], after[2], after[3])


def _is_end_of_sid_key(after_key):
    """True when after_key marks completion of after_key[0] so discovery resumes strictly at sid > after_key[0]."""
    return (after_key is not None
            and after_key[1] >= _CANDIDATE_END_OF_SID
            and after_key[2] >= _CANDIDATE_END_OF_SID
            and after_key[3] == '')


def _origin_seq(origin):
    """Extract the positive integer event seq from a 'store:seq' cursor string, or None."""
    if not isinstance(origin, str) or ':' not in origin:
        return None
    tail = origin.rsplit(':', 1)[1]
    return int(tail) if tail.isdigit() else None


def _retired_lookup(ws):
    """Build (through, origins_frozenset) once per sid for O(1) retired-stream membership checks."""
    if not isinstance(ws, dict):
        return 0, frozenset()
    cont = (ws.get('continuations') or {}).get('stream')
    if not isinstance(cont, dict):
        return 0, frozenset()
    through = cont.get('through')
    through_int = through if type(through) is int and through > 0 else 0
    origins = cont.get('origins')
    if isinstance(origins, list) and origins:
        return through_int, frozenset(x for x in origins if type(x) is int and x > through_int)
    return through_int, frozenset()


def _seed_min_pending(state, ws):
    """Extract (open_origins, min_pending_seq) from row-set open origins and working_store active/limited origins."""
    open_origins = set()
    min_pending = None
    for scopes in (state.get('generations') or {}).values():
        if isinstance(scopes, dict):
            for sinfo in scopes.values():
                open_orig = sinfo.get('open_origin') if isinstance(sinfo, dict) else None
                if isinstance(open_orig, str) and open_orig:
                    open_origins.add(open_orig)
                    oseq = _origin_seq(open_orig)
                    if oseq is not None:
                        min_pending = oseq if min_pending is None else min(min_pending, oseq)
    if isinstance(ws, dict):
        prog = ws.get('in_progress')
        if isinstance(prog, dict):
            pseq = _origin_seq(prog.get('origin'))
            if pseq is not None:
                min_pending = pseq if min_pending is None else min(min_pending, pseq)
        for lim_orig in (ws.get('limitations') or {}):
            lseq = _origin_seq(lim_orig)
            if lseq is not None:
                min_pending = lseq if min_pending is None else min(min_pending, lseq)
    return open_origins, min_pending


def _row_pins_floor(raw_row, origin, open_origins):
    """True when an unretired assistant row may still need retirement and must constrain the stream floor."""
    if not isinstance(raw_row, dict):
        return True
    if (not raw_row.get('stream_types')
            and raw_row.get('status') != 'partial'
            and str(origin) not in open_origins):
        return False
    return True


def _floor_compactable(ws, min_pending):
    """Return a new retired stream floor > current through when >=32 origins lie strictly below min_pending, else None."""
    if not isinstance(ws, dict):
        return None
    st_cont = (ws.get('continuations') or {}).get('stream')
    if not isinstance(st_cont, dict):
        return None
    r_origins = [x for x in (st_cont.get('origins') or ()) if type(x) is int]
    if len(r_origins) < 32:
        return None
    r_through = int(st_cont.get('through', 0) or 0)
    compactable = [x for x in r_origins if min_pending is None or x < min_pending]
    if compactable and max(compactable) > r_through:
        return max(compactable)
    return None


def _task_run_key(task, run):
    """An index key, not the proof: preserve Python equality of JSON numbers (True == 1 == 1.0)."""
    def normalize(value):
        if isinstance(value, bool) or isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        return value
    return json.dumps(normalize([task, run]), sort_keys=True)


def _task_tool_key(tool):
    """Keep ordinary text keys; JSON-escaped lone surrogates need SQLite's binary binding instead."""
    try:
        tool.encode('utf-8')
    except UnicodeEncodeError:
        return tool.encode('utf-8', 'surrogatepass')
    return tool


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise ValueError('state directory must be owned, not a symlink')
    path.chmod(0o700)
    sync_directory(path)
    sync_directory(path.parent)
    return path


AGY_KINDS = agy_control.KINDS


def agy_execution_facts(record):
    """An execution record's indexed launch facts, as ``agy_versions`` keeps them: (program, socket core, parent)."""
    from .catalog.rules import socket_core
    return record.get('program'), socket_core(record.get('socket')), record.get('parent')


def agy_order_facts(entry):
    """Native identity and byte-range metadata for the body-free kept-order index."""
    normalized = entry.get('normalized') if isinstance(entry, dict) else None
    facts = (entry.get('generation'), entry.get('native_session_id'),
             *((normalized.get('step_index'), normalized.get('cursor')) if isinstance(normalized, dict) else (None, None))) \
        if isinstance(entry, dict) else (None,) * 4
    if not agy_reads.orderable(*facts):
        return None
    start, end = entry.get('offset'), entry.get('end')
    if type(start) is not int or type(end) is not int:
        parts = facts[3].split(':')
        try:
            start, end = int(parts[1]), int(parts[2])
        except (IndexError, ValueError):
            start, end = 0, 0
    return (*facts, start, end, normalized.get('type'), normalized.get('source'), entry.get('status'))


def agy_record_facts(kind, key, body):
    """An execution's indexed launch identity; native byte facts have their own body-free append seam."""
    if kind == 'execution' and str(key) == '':
        return agy_execution_facts(body)
    return None


ORDER_STEP_S = 0.012  # a build batch stops writing past this, so its transaction stays well under 20 ms (§6 R3)


class OrderBuild:
    """One execution's kept order under construction ([ap:NQ6Z23] §6 R3), held in memory by its Store: the snapshot's
    high-water mark, the planned rows not yet written, and what the catch-up compares against. A crash loses it; the
    backfill then deletes its building epoch and builds again from the start."""

    def __init__(self, host_uuid, plan):
        self.host_uuid, self.mark, self.epoch = host_uuid, plan['mark'], None
        self.rows = deque(plan['rows'])
        self.conversations = dict(plan['conversations'])  # native session -> (index, its first canonical key)
        self.schedule = {'complete': plan['schedule']['complete'], 'calls': list(plan['schedule']['calls'])}
        self.next_ord, self.last = 0, None  # last: the newest row's (conversation, step)
        self.delta, self.delta_mark = None, None  # a large catch-up computed off the loop


def private_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    sync_directory(Path(path).parent)


# @beacon[
#   id=opc@ClaudeEventStore,
#   slice_labels=opc-basic,opc-host-store,
#   kind=ast,
#   comment=Own the shared WAL store and group-sync funnel; Neon uses five tiny typed control tables, exact Send rehydration, direct write-on-change versions and a body-free byte index after an atomic verified v1 transfer and direct body-table drop.,
# ]
class Store:
    # Line R2's five seams as class defaults ([ap:BQKQDF] 111): a Store built without __init__ (R1's projector
    # stand-in, item 37, or any other) commits inline exactly as before R2; __init__ sets the same values.
    commit_seq = 0
    sync_hook = None
    raw_hook = None
    created_hook = None
    group_files = None
    defer = 0
    record_filter = None
    # Line E's two record holders (slice 6), the same defaults __init__ sets: no inventory, no kept last writes; and the
    # rows mode an open could know (slice 8): a Store built without __init__ keeps today's inline row work.
    inventory = None
    keep_record = None
    rows_open_mode = 'file'
    journal_hook = None
    journal_commit_hook = None
    observations_indexed = False  # N2: set by observations_owner_index at open; a stand-in store offers no owner deletes
    observations_index_error = None

    def __init__(self, root):
        opened_at = time.monotonic()
        self.root = private_dir(root)
        self.db = sqlite3.connect(self.root / 'host.sqlite3')
        (self.root / 'host.sqlite3').chmod(0o600)
        self.db.row_factory = sqlite3.Row
        if self.db.execute('PRAGMA page_count').fetchone()[0] == 0:
            self.db.execute('PRAGMA auto_vacuum=INCREMENTAL')
        self.db.execute('PRAGMA journal_mode=WAL')
        # Desk-344: once a checkpoint has copied the log back, the first commit of the restarted log truncates
        # the WAL file to this size, so a log that grew (a VACUUM, a device stall) gives its disk back.
        self.db.execute(f'PRAGMA journal_size_limit={HOST_WAL_LIMIT}')
        self.db.execute('PRAGMA synchronous=FULL')
        indexed =self.db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='events_by_session'").fetchone()
        started = time.monotonic()
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipts(sid TEXT, mid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,mid));
        CREATE TABLE IF NOT EXISTS controls(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS escalations(
          id TEXT PRIMARY KEY, sid TEXT NOT NULL, kind TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('open','resolved')),
          detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
          created_at REAL NOT NULL, resolved_at REAL);
        CREATE INDEX IF NOT EXISTS escalations_by_session ON escalations(sid,status);
        CREATE TABLE IF NOT EXISTS workflowy_invocations(
          sid TEXT NOT NULL, generation INTEGER NOT NULL, invocation_id TEXT NOT NULL,
          request_id TEXT, signature TEXT, input_raw TEXT,
          outcomes_json TEXT NOT NULL CHECK(json_valid(outcomes_json)),
          PRIMARY KEY(sid,generation,invocation_id));
        CREATE TABLE IF NOT EXISTS recoveries(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS quota_checks(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS observations(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS observer_recoveries(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
          sid TEXT, generation INTEGER, time REAL, kind TEXT, detail TEXT,
          stream TEXT, offset INTEGER, length INTEGER);
        -- Every matching frame survives; coverage is one sentinel row, not a negative cache with an expiry.
        CREATE TABLE IF NOT EXISTS task_inputs(sid TEXT NOT NULL, generation INTEGER NOT NULL,
          kind TEXT NOT NULL, lookup_key TEXT NOT NULL, seq INTEGER NOT NULL,
          PRIMARY KEY(sid,generation,kind,lookup_key,seq));
        -- An older writer (or any append without parsed input indexing) cannot leave false complete coverage.
        -- The current writer restores the sentinel only after indexing the frame, in that same batch.
        CREATE TRIGGER IF NOT EXISTS task_inputs_uncovered AFTER INSERT ON events
          WHEN NEW.kind='native_frame' AND NEW.stream='stdout'
          BEGIN
            DELETE FROM task_inputs WHERE sid=NEW.sid AND generation=NEW.generation AND kind='coverage';
          END;
        -- One row per native result, written once: its identity (duplicate detection) and, for a background
        -- result (no input, so no receipt holds it), its summary. Never part of the session record.
        CREATE TABLE IF NOT EXISTS results(sid TEXT, identity TEXT, seq INTEGER, background INTEGER, body TEXT,
          PRIMARY KEY(sid,identity));
        CREATE INDEX IF NOT EXISTS results_by_seq ON results(sid, background, seq);
        -- One session's events without walking every session's (startup gap checks, replay/incidents by session).
        CREATE INDEX IF NOT EXISTS events_by_session ON events(sid);
        CREATE TABLE IF NOT EXISTS stream_ends(sid TEXT, generation INTEGER, stream TEXT, end INTEGER NOT NULL,
          PRIMARY KEY(sid, generation, stream));
        CREATE TABLE IF NOT EXISTS rows(sid TEXT, scope TEXT, seq INTEGER, ordinal INTEGER,
          origin TEXT, generation INTEGER, kind TEXT, uuid TEXT, changed INTEGER, body_changed INTEGER,
          body TEXT NOT NULL, PRIMARY KEY(sid, scope, seq));
        CREATE INDEX IF NOT EXISTS rows_by_origin ON rows(sid, origin);
        CREATE INDEX IF NOT EXISTS rows_by_changed ON rows(sid, scope, changed);
        CREATE INDEX IF NOT EXISTS rows_by_ordinal ON rows(sid, ordinal);
        CREATE TABLE IF NOT EXISTS row_parts(sid TEXT, origin TEXT, part INTEGER, body TEXT NOT NULL,
          PRIMARY KEY(sid, origin, part));
        CREATE TABLE IF NOT EXISTS row_keys(sid TEXT, kind TEXT, k TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid, kind, k));
        CREATE TABLE IF NOT EXISTS row_diagnostics(sid TEXT, scope TEXT, n INTEGER, body TEXT NOT NULL,
          PRIMARY KEY(sid, scope, n));
        CREATE TABLE IF NOT EXISTS row_incidents(sid TEXT, n INTEGER, body TEXT NOT NULL, PRIMARY KEY(sid, n));
        CREATE TABLE IF NOT EXISTS working_store(sid TEXT PRIMARY KEY, body TEXT NOT NULL);
        -- Antigravity uses this same connection and commit funnel, never Claude's
        -- sessions, Catalog hooks, rows, account walks or effects receipts.
        CREATE TABLE IF NOT EXISTS agy_events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL,
          body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS agy_events_by_owner ON agy_events(host_uuid,seq);
        CREATE TABLE IF NOT EXISTS agy_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agy_versions(
          host_uuid TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL,
          program TEXT, socket TEXT, parent TEXT, records_version INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS agy_versions_by_version ON agy_versions(version,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_program ON agy_versions(program,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_socket ON agy_versions(socket,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_parent ON agy_versions(parent,host_uuid);
        -- Part 1 ([ap:NQ6Z23] §5.4, §5.7): each execution's stored card, and its persistent marks (card 0 =
        -- publication owed; ordered 0 = the kept order owed). derived_version: the head this code last derived at.
        CREATE TABLE IF NOT EXISTS agy_cards(host_uuid TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agy_backfill(host_uuid TEXT PRIMARY KEY, card INTEGER NOT NULL,
          ordered INTEGER NOT NULL, order_epoch INTEGER NOT NULL DEFAULT 0, building_epoch INTEGER, schedule TEXT);
        -- Body-free native byte ranges. Epoch and conversation retain the existing atomic rebuild protocol.
        CREATE TABLE IF NOT EXISTS agy_event_order(
          host_uuid TEXT NOT NULL, epoch INTEGER NOT NULL, ord INTEGER NOT NULL, conversation INTEGER NOT NULL,
          native_session_id TEXT NOT NULL, step_index INTEGER NOT NULL, generation INTEGER NOT NULL,
          offset INTEGER NOT NULL, end INTEGER NOT NULL, type TEXT, source TEXT, status TEXT,
          PRIMARY KEY(host_uuid, epoch, ord), UNIQUE(host_uuid, epoch, native_session_id, step_index));
        INSERT OR IGNORE INTO agy_meta VALUES ('version','0');
        INSERT OR IGNORE INTO agy_meta VALUES ('derived_version','0');
        ''')
        self.observations_owner_index()
        indexing = None if indexed else round(time.monotonic() - started, 3)
        if indexing is not None and not self.db.execute('SELECT EXISTS(SELECT 1 FROM events)').fetchone()[0]:
            indexing = None  # a new, empty store: nothing was migrated
        self.db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('identity', uuid.uuid4().hex))
        self.db.commit()
        self.identity = self.db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
        self.depth = 0          # open batch() levels; writes commit only when the outermost one closes
        self.dirty = {}         # sid -> session record object written at that commit (once per batch)
        self.batch_high = 0     # highest event seq handed out in the open transaction
        self.seq_floor = 0      # after a rolled-back batch: no later event reuses a seq it handed out
        self.synced = set()     # raw files whose directory entry this process has fsynced
        self.rows_writer = None  # the host installs its synchronous append hook, never a second connection
        # The Catalog's seams (contract rev 1 §2, §10; None until a Catalog attaches): record_hook(sid, record, text) runs
        # inside the record's own transaction at both record-write points; commit_hook(committed) after the commit,
        # or with False when the write failed or rolled back. Neither may raise.
        self.record_hook = None
        self.commit_hook = None
        self.agy_card_hook = None  # Part 1 §5.7: agy_card_hook(host_uuid) after a changed agy_put; wakes the card publisher
        self.agy_wakes = set()  # published only after the outer transaction, including observer apply_frame
        # Part 1 §6 R3, the kept order's rebuilds: the builds under way (in memory: a crash loses them, and the sweep
        # deletes their epochs), the epochs owed a batched delete, and the newest steps' accounts (kind, rows, ms, epoch).
        self.order_builds, self.order_strays, self.order_scanned = {}, deque(), False
        self.order_steps = deque(maxlen=64)
        self.control_ttl_after = {}
        # Line E's seam (slice 9, contract rev 1 §9; None until the agenda attaches): journal_hook(table, sid, key, body,
        # rowid) runs inside a non-session row's own transaction, right after its write in put, the one write point of
        # the journal tables the agenda derives from. It never raises. journal_commit_hook(committed), the agenda's own
        # commit_hook ([ap:NJTCZZ] item 2), runs beside the Catalog's when a batch commits or rolls back, and when an
        # unbatched journal put commits or fails: what the agenda remembers of a transaction is believed only then.
        self.journal_hook = None
        self.journal_commit_hook = None
        # Line R2's seams (contract [ap:GVRRGJ] R2.3; None until syncer.attach installs group sync): commit_seq counts
        # the commits of the two funnels (batch, commit); sync_hook(deferred) runs after each, and raw_hook(path, stream)
        # returning True replaces append_bytes' fsync. defer > 0 is an open deferred() scope. record_filter(sid, record)
        # answering False holds a batch's record write (R2.13: only volatile keys changed since its last write).
        self.commit_seq = 0
        self.sync_hook = None
        self.raw_hook = None
        self.created_hook = None
        # Part 1 R5: the Syncer while it runs group sync (its private_dir and private_file, the group variants), so the
        # files Neon retains are made with no sync on the core's thread and synced by the next log round; None inline.
        self.group_files = None
        self.defer = 0
        self.record_filter = None
        self._rows_counters = None
        self.rows_changed, self.rows_deleted = set(), {}  # touched sids / pending events deleted in this batch
        # Line E (slice 6): the core holds what is live, never every record. session_cache: sid -> (record, its
        # committed JSON), each live session's last committed write, the comparison base of line R2's record_filter
        # (R2.13: the record exactly as the table holds it). Kept under group sync only, for the sids keep_record names
        # (the host's live sessions; Host.lifecycle_tick drops the rest), so it is bounded by the live set; a failed
        # write or a rollback empties it (each record is then written once more, and kept again).
        self.session_cache = {}
        self.keep_record = None
        # inventory: sid -> (record, its committed JSON) in table order, every decodable record: the old list path's
        # (the oracle's) inventory, asked in production only while the Catalog is not serving ([ap:BQKQDF] 89, widened
        # by 95: a first build, a repair after another writer). Filled by its first reader (cached_sessions), never at
        # open; changed only when a record write commits; dropped by a failed write, a rollback, or drop_inventory
        # (the host's, once the Catalog serves), and then nothing in production fills it again.
        self.inventory = None
        self.unreadable_sessions = {}  # in-memory inventory only; exact lookups never substitute a record
        self.agy_control_schema()
        self.agy_forgotten_schema()
        self.seed_agy_versions()
        self.agy_order_schema()
        self.mark_underived_agy()
        self.db.commit()
        self.phase1_control_schema()
        self.older_writer = False  # set by migrate_rows when it distrusts the stream-end cache: startup walks every record
        self.rows_open_mode = self.open_rows_mode()  # this start's rows mode, as far as an open can know it (line E)
        migrate_at = time.monotonic()
        self.migrate(indexing)
        migrate_ms = (time.monotonic() - migrate_at) * 1000
        # File mode (line R1, R1.10's first request): the legacy row tables are frozen and the Projector reports the
        # rows, so the store keeps no row counters and tracks no row touches.
        self.startup_timings = {'store_open_ms': round((time.monotonic() - opened_at) * 1000 - migrate_ms, 3),
                                'migrate_ms': round(migrate_ms, 3)}

    # @beacon[
    #   id=opc@Store.phase1_control_schema,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=One explicit Store.batch transaction transfers only pending escalation bodies before dropping dead tables and recreates legacy receipts with exact text compaction, event-backed queued sequences and a non-retreating receipt counter; never promotes or rewrites event, Neon or conversation rows.,
    # ]
    def phase1_control_schema(self):
        """Keep live control facts atomically; dead tables are dropped rather than migrated."""
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        receipt_columns = {r[1] for r in self.db.execute('PRAGMA table_info(receipts)')}
        with self.batch():
            # DDL is transactional only after an explicit BEGIN (batch otherwise begins on first DML).
            self.db.execute('BEGIN')
            if 'incidents' in tables:
                for sid, raw in self.db.execute(
                        "SELECT sid, record FROM sessions WHERE json_valid(record) "
                        "AND json_array_length(record,'$.pending_escalations')>0"):
                    record = json.loads(raw)
                    for rid in record.get('pending_escalations') or ():
                        row = self.db.execute('SELECT body FROM incidents WHERE sid=? AND rid=?',
                                              (sid, rid)).fetchone()
                        if row is not None:
                            body = decode_incident(json.loads(row[0]), view='current')
                            self.db.execute(
                                'INSERT INTO escalations VALUES (?,?,?,?,?,?,?)',
                                (rid, sid, body['category'], 'open', json.dumps(body, ensure_ascii=False),
                                 float(body['time']), None))
            for table in ('incidents', 'permissions', 'watch_coverage', 'watch_notices', 'row_sets'):
                self.db.execute(f'DROP TABLE IF EXISTS {table}')
            self.db.execute("DELETE FROM meta WHERE key='stream_ends_through'")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('rows_projection','file')")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('rows_projection_running','file')")
            if not {'body_sha256', 'queued', 'accepted_seq', 'created_at'} <= receipt_columns:
                self.db.execute('''CREATE TABLE receipts_new(
                    sid TEXT NOT NULL, mid TEXT NOT NULL, body TEXT NOT NULL, body_sha256 TEXT NOT NULL,
                    queued INTEGER NOT NULL DEFAULT 0 CHECK(queued IN (0,1)), accepted_seq INTEGER,
                    created_at REAL NOT NULL, PRIMARY KEY(sid,mid))''')
                now, highest = time.time(), 0
                for sid, mid, raw in self.db.execute('SELECT sid, mid, body FROM receipts'):
                    body = json.loads(raw)
                    seq = None
                    cursor = body.get('intent_cursor')
                    if isinstance(cursor, str) and cursor.rsplit(':', 1)[-1].isdigit():
                        seq = int(cursor.rsplit(':', 1)[-1])
                    if seq is None and 'events' in tables:
                        row = self.db.execute(
                            "SELECT seq FROM events WHERE sid=? AND kind='stdin_intent' "
                            "AND json_extract(detail,'$.intent_kind')='user' "
                            "AND json_extract(detail,'$.message_uuid')=? ORDER BY seq LIMIT 1", (sid, mid)).fetchone()
                        seq = row[0] if row is not None else None
                    queued = int(seq is not None)
                    highest = max(highest, seq or 0)
                    packed, sha = self._receipt_storage(body)
                    self.db.execute('INSERT INTO receipts_new VALUES (?,?,?,?,?,?,?)',
                                    (sid, mid, packed, sha, queued, seq,
                                     float(body.get('accepted_at') or body.get('time') or now)))
                max_events = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
                previous = self.db.execute("SELECT value FROM meta WHERE key='receipt_seq'").fetchone()
                highest = max(highest, int(max_events or 0), int(previous[0]) if previous else 0)
                self.db.execute('DROP TABLE receipts')
                self.db.execute('ALTER TABLE receipts_new RENAME TO receipts')
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('receipt_seq',?)", (str(highest),))
            self.db.execute('CREATE INDEX IF NOT EXISTS receipts_by_accepted ON receipts(sid,queued,accepted_seq) '
                            'WHERE queued=1')

    @staticmethod
    def _receipt_storage(body):
        """Store one exact original, retaining a distinct submission and every status field."""
        stored = dict(body)
        original = stored.get('original') or ''
        sha = hashlib.sha256(original.encode('utf-8')).hexdigest()
        stored['body_sha256'] = sha
        if stored.get('submitted') == original:
            stored['submitted'] = None
        return json.dumps(stored, ensure_ascii=False), sha

    @staticmethod
    def _receipt_read(row):
        """The sole rehydration boundary, shared by exact, list and IPC receipt readers."""
        body = json.loads(row['body'])
        body.setdefault('original', None)
        body['body_sha256'] = row['body_sha256']
        if body.get('submitted') is None:
            body['submitted'] = body.get('original')
        return body

    def get_receipt(self, sid, mid):
        row = self.db.execute('SELECT body, body_sha256 FROM receipts WHERE sid=? AND mid=?', (sid, mid)).fetchone()
        return self._receipt_read(row) if row is not None else None

    def admit_receipt(self, sid, mid, body):
        """Allocate the durable acceptance sequence inside the caller's admission transaction."""
        if not self.depth:
            raise RuntimeError('receipt admission requires Store.batch')
        seq = int(self.db.execute("SELECT value FROM meta WHERE key='receipt_seq'").fetchone()[0]) + 1
        self.db.execute("UPDATE meta SET value=? WHERE key='receipt_seq'", (str(seq),))
        self.put('receipts', sid, body, mid)
        self.db.execute('UPDATE receipts SET queued=1, accepted_seq=? WHERE sid=? AND mid=?', (seq, sid, mid))
        return seq

    # @beacon[
    #   id=opc@Store.workflowy_invocation_put,
    #   slice_labels=opc-host-store,opc-claude-seats,
    #   kind=ast,
    #   comment=Keep only active-generation Workflowy associations, exact response decisions and observed outcomes keyed by invocation ID; supports same-generation warm adoption without a permissions table or an event-history lookup, and generation exit wipes all rows.,
    # ]
    def workflowy_invocation_put(self, sid, generation, invocation, *, decision=None, outcome=None):
        """One active logical invocation, including every reissue's binding and committed outcome."""
        key = invocation['invocation_id']
        existing = self.db.execute(
            'SELECT outcomes_json FROM workflowy_invocations WHERE sid=? AND generation=? AND invocation_id=?',
            (sid, generation, key)).fetchone()
        facts = json.loads(existing[0]) if existing else {'decisions': {}, 'outcomes': []}
        if decision is not None:
            # Keep response bytes and the association, not redundant lexical permission payloads.
            facts['decisions'][decision['request_id']] = {
                k: copy.deepcopy(decision[k]) for k in
                ('request_id', 'request_cursor', 'request_hash', 'decision_generation',
                 'response_raw', 'workflowy_invocation') if k in decision}
        if outcome is not None:
            facts['outcomes'].append(outcome)
        self.db.execute(
            'INSERT INTO workflowy_invocations VALUES (?,?,?,?,?,?,?) ON CONFLICT(sid,generation,invocation_id) '
            'DO UPDATE SET request_id=excluded.request_id, signature=excluded.signature, '
            'input_raw=excluded.input_raw, outcomes_json=excluded.outcomes_json',
            (sid, generation, key, invocation.get('permission_request_id'),
             json.dumps(invocation.get('signature'), ensure_ascii=False), invocation.get('input_raw'),
             json.dumps(facts, ensure_ascii=False)))
        self.commit()

    def workflowy_invocation_facts(self, sid, generation):
        decisions, outcomes = [], []
        for (raw,) in self.db.execute(
                'SELECT outcomes_json FROM workflowy_invocations WHERE sid=? AND generation=? ORDER BY rowid',
                (sid, generation)):
            facts = json.loads(raw)
            decisions.extend(facts['decisions'].values())
            outcomes.extend(facts['outcomes'])
        return decisions, outcomes

    def retire_generation(self, sid, generation):
        """Generation exit retains no invocation or terminal/responded control payloads."""
        with self.batch(defer_sync=True):
            self._retire_generation_rows(sid, generation)

    def _retire_generation_rows(self, sid, generation):
        """Share explicit exit and committed closed-record cleanup inside their own transaction."""
        self.db.execute('DELETE FROM workflowy_invocations WHERE sid=? AND generation=?', (sid, generation))
        self.db.execute(
            "DELETE FROM controls WHERE sid=? AND json_extract(body,'$.generation')=? AND ("
            "json_extract(body,'$.response') IS NOT NULL OR json_extract(body,'$.responded')=1 OR "
            "json_extract(body,'$.status') IN "
            "('success','error','replied','applied','no_op_applied','superseded','refused',"
            "'unsupported','cancelled','withheld','uncertain','mismatch'))", (sid, generation))

    def meta_get(self, key, default=None):
        """Read one JSON-encoded host lifecycle key from the existing ``meta(key, value)`` table (§5.3)."""
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        if row is None or row[0] is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default

    def meta_set(self, key, value, *, defer_sync=False):
        """Write one JSON-encoded host lifecycle key into the existing ``meta(key, value)`` table (§5.3)."""
        raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        with self.batch(defer_sync=defer_sync):
            self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, raw))
        return value

    def meta_put(self, key, value):
        """Durably write one JSON-encoded host lifecycle value to the existing ``meta`` table (§5.3)."""
        return self.meta_set(key, value, defer_sync=False)

    def claim_envelope_unreviewed(self, names, *, defer_sync=False):
        """Remember unreviewed envelope names once host-wide in ``meta``; return only names not yet raised."""
        candidates = [name for name in names if isinstance(name, str) and name]
        if not candidates:
            return []
        stored = self.meta_get('lifecycle.envelope_unreviewed_raised', [])
        raised = set(stored) if isinstance(stored, list) else set()
        fresh = sorted(set(candidates) - raised)
        if fresh:
            self.meta_set('lifecycle.envelope_unreviewed_raised', sorted(raised | set(fresh)), defer_sync=defer_sync)
        return fresh

    # @beacon[
    #   id=opc@Store.migrate,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Retain the existing one-time event-index and result-copy upgrade under its meta marker, leaving unreadable session bytes untouched; no inline row-set migration or dead-table v2 promotion runs at open.,
    # ]
    def migrate(self, indexing):
        """One-time store upgrades, journaled in ``meta`` and the service log: the events index (built on first open)
        and the result copies a session record used to carry (``result_identities``, ``synthetic_results``), moved
        into their own rows. On a copy of the live store (787K events, 72 records): about 0.6 s for the index, 16 ms
        for the result copies. The copies' scan reads every record, so it runs once per store: its completion is
        marked in ``meta`` (``migration_unit2_scanned``, a key of its own: the Catalog watches ``migration_unit2``,
        which names records rewritten in place), and only an older writer (``older_writer``) makes it run again
        (line E, slice 7: no history scan at an ordinary open; no host since the move writes a copy)."""
        scanned = self.db.execute("SELECT 1 FROM meta WHERE key='migration_unit2_scanned'").fetchone()
        if scanned is not None and indexing is None and not self.older_writer:
            return
        started, moved = time.monotonic(), 0
        rows = self.db.execute("SELECT sid, CAST(record AS BLOB) FROM sessions WHERE record LIKE '%\"result_identities\"%' "
                               "OR record LIKE '%\"synthetic_results\"%'").fetchall()
        for sid, text in rows:
            try:
                record = self.decode_session(text)
                if not isinstance(record, dict) or not {'result_identities', 'synthetic_results'} & set(record):
                    continue
                for identity in record.pop('result_identities', None) or []:
                    self.db.execute('INSERT OR IGNORE INTO results VALUES (?,?,?,?,?)',
                                    (sid, str(identity), None, 0, None))
                for summary in record.pop('synthetic_results', None) or []:
                    cursor = str(summary.get('cursor') or '')
                    tail = cursor.rsplit(':', 1)[-1]
                    self.db.execute('INSERT OR IGNORE INTO results VALUES (?,?,?,?,?)',
                                    (sid, 'legacy-background:' + cursor, int(tail) if tail.isdigit() else None, 1,
                                     json.dumps(summary, ensure_ascii=False)))
            except (ValueError, TypeError, AttributeError):
                continue  # a record this cannot read stays as it is (reconstruction marks it); never a failed start
            self.db.execute('UPDATE sessions SET record=? WHERE sid=?', (json.dumps(record, ensure_ascii=False), sid))
            moved += 1
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('migration_unit2_scanned', json.dumps(
            {'at': time.time(), 'moved': moved, 'seconds': round(time.monotonic() - started, 3)})))
        if not moved and indexing is None:
            self.commit()  # the scan's done mark alone (line E): the next open reads no record for it
            return
        done = {'at': time.time(), 'events_index_seconds': indexing, 'result_copies_moved_from_records': moved,
                'result_copies_seconds': round(time.monotonic() - started, 3)}
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('migration_unit2', json.dumps(done)))
        self.db.commit()
        print(f'claude host store: one-time migration {json.dumps(done)}', file=sys.stderr, flush=True)

    def event_head(self):
        """Committed AUTOINCREMENT allocation high-water from sqlite_sequence (0 initially); never retreats on deletion."""
        try:
            row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            seq = int(row[0]) if row and row[0] is not None else 0
        except sqlite3.OperationalError:
            seq = 0
        if seq == 0:
            mx = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
            return max(seq, int(mx or 0))
        return seq

    def _store_epoch(self):
        row = self.db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
        return str(row[0]) if row is not None and row[0] is not None else '0'

    def _working_store_row(self, sid):
        try:
            row = self.db.execute('SELECT body FROM working_store WHERE sid=?', (sid,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row is not None:
            try:
                parsed = json.loads(row[0])
                if isinstance(parsed, dict) and parsed.get('schema') == 1:
                    return parsed
            except ValueError:
                pass
        return _default_working_store()

    def _tombstone_working_store(self, sid):
        try:
            row = self.db.execute('SELECT CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()
            if row is None:
                return None
            record = self.decode_session(row[0])
            archived = record.get('archived') if isinstance(record, dict) else None
            if isinstance(archived, dict):
                ws = record.get('working_store') or archived.get('working_store')
                if isinstance(ws, dict) and ws.get('schema') == 1:
                    return ws
                return {'schema': 1, 'revision': 0, 'through': 0, 'reason': 'conversation_forgotten',
                        'complete': {'rows': False, 'activity': False, 'inputs': False,
                                     'incidents': False, 'raw_events': False}}
        except (ValueError, TypeError, sqlite3.Error):
            pass
        return None

    def _global_working_store(self):
        data = _default_global_working_store()
        try:
            row = self.db.execute("SELECT value FROM meta WHERE key='working_store_global'").fetchone()
            if row is not None and row[0]:
                parsed = json.loads(row[0])
                if isinstance(parsed, dict) and parsed.get('schema') == 1:
                    data.update(parsed)
            rev_row = self.db.execute("SELECT value FROM meta WHERE key='working_store_revision'").fetchone()
            if rev_row is not None and str(rev_row[0]).isdigit():
                data['revision'] = max(int(data.get('revision', 0)), int(rev_row[0]))
        except (ValueError, sqlite3.Error):
            pass
        return data

    def _save_global_working_store(self, data):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                        ('working_store_revision', str(int(data['revision']))))
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                        ('working_store_global', json.dumps(data, ensure_ascii=False, separators=(',', ':'))))

    def source_revision(self, sid=None):
        """Local per-sid monotonic maintenance revision when sid is given, else global revision."""
        if sid:
            tomb = self._tombstone_working_store(sid)
            if tomb is not None:
                return int(tomb.get('revision', 0))
            try:
                row = self.db.execute('SELECT body FROM working_store WHERE sid=?', (sid,)).fetchone()
            except sqlite3.OperationalError:
                row = None
            if row is not None:
                try:
                    return int(json.loads(row[0]).get('revision', 0))
                except (ValueError, TypeError):
                    return 0
            return 0
        return int(self._global_working_store().get('revision', 0))

    def _retention_info(self, seq, sid=None):
        """Compute (gap, retention_dict) for replay(cursor=seq, sid=sid)."""
        if sid:
            tomb = self._tombstone_working_store(sid)
            if tomb is not None:
                through = int(tomb.get('through', tomb.get('retired_through', 0)) or 0)
                rev = int(tomb.get('revision', 0))
                complete = {'rows': False, 'activity': False, 'inputs': False,
                            'incidents': False, 'raw_events': False}
                # Any forgotten session (including pre-upgrade tombstones with through=0 and tail cursors)
                # signals gap=True so frozen replay_complete evaluates complete[domain] (all False).
                return True, {'schema': 1, 'revision': rev, 'through': through,
                              'reason': 'conversation_forgotten', 'complete': complete}
            try:
                row = self.db.execute('SELECT body FROM working_store WHERE sid=?', (sid,)).fetchone()
            except sqlite3.OperationalError:
                row = None
            ws = None
            if row is not None:
                try:
                    ws = json.loads(row[0])
                except ValueError:
                    ws = None
            if ws is None:
                return False, {'schema': 1, 'revision': 0, 'through': 0, 'reason': None,
                               'complete': {'rows': True, 'activity': True, 'inputs': True,
                                            'incidents': True, 'raw_events': False}}
            rev = int(ws.get('revision', 0))
            through = int(ws.get('retired_through', 0) or 0)
            reason = ws.get('reason')
            if reason == 'conversation_forgotten':
                complete = {'rows': False, 'activity': False, 'inputs': False,
                            'incidents': False, 'raw_events': False}
                return True, {'schema': 1, 'revision': rev, 'through': through,
                              'reason': 'conversation_forgotten', 'complete': complete}
            if through > 0:
                complete = {'rows': True, 'activity': True, 'inputs': True,
                            'incidents': True, 'raw_events': False}
                return seq < through, {'schema': 1, 'revision': rev, 'through': through,
                                       'reason': reason or 'finalized_stream_compaction', 'complete': complete}
            return False, {'schema': 1, 'revision': rev, 'through': 0, 'reason': None,
                           'complete': {'rows': True, 'activity': True, 'inputs': True,
                                        'incidents': True, 'raw_events': False}}
        g = self._global_working_store()
        rev = int(g.get('revision', 0))
        compacted = int(g.get('compacted_through', 0) or 0)
        forgotten = int(g.get('forgotten_through', 0) or 0)
        through = max(compacted, forgotten)
        gap = seq < through if through > 0 else False
        if forgotten > 0 and seq < forgotten:
            return True, {'schema': 1, 'revision': rev, 'through': through,
                          'reason': 'conversation_forgotten',
                          'complete': {'rows': False, 'activity': False, 'inputs': False,
                                       'incidents': False, 'raw_events': False}}
        if compacted > 0 and seq < compacted:
            return True, {'schema': 1, 'revision': rev, 'through': through,
                          'reason': 'finalized_stream_compaction',
                          'complete': {'rows': True, 'activity': True, 'inputs': True,
                                       'incidents': True, 'raw_events': False}}
        if forgotten > 0:
            return False, {'schema': 1, 'revision': rev, 'through': through,
                           'reason': 'conversation_forgotten',
                           'complete': {'rows': False, 'activity': False, 'inputs': False,
                                        'incidents': False, 'raw_events': False}}
        if compacted > 0:
            return False, {'schema': 1, 'revision': rev, 'through': through,
                           'reason': 'finalized_stream_compaction',
                           'complete': {'rows': True, 'activity': True, 'inputs': True,
                                        'incidents': True, 'raw_events': False}}
        return False, {'schema': 1, 'revision': rev, 'through': 0, 'reason': None,
                       'complete': {'rows': True, 'activity': True, 'inputs': True,
                                    'incidents': True, 'raw_events': False}}

    def record_forget_tombstone(self, sid, record):
        """Inside Host.forget's batch: copy final local revision/loss fact onto the archived tombstone and advance global frontier."""
        ws = self._working_store_row(sid)
        max_sid_seq = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        through = max(int(ws.get('retired_through', 0) or 0), int(max_sid_seq or 0))
        rev = int(ws.get('revision', 0)) + 1
        tomb_ws = {'schema': 1, 'revision': rev, 'through': through, 'reason': 'conversation_forgotten',
                   'complete': {'rows': False, 'activity': False, 'inputs': False,
                                'incidents': False, 'raw_events': False}}
        if isinstance(record.get('archived'), dict):
            record['working_store'] = tomb_ws
        existing_ws = self.db.execute('SELECT 1 FROM working_store WHERE sid=?', (sid,)).fetchone()
        if existing_ws is not None:
            ws.update(revision=rev, retired_through=through, reason='conversation_forgotten',
                      complete=tomb_ws['complete'], in_progress=None)
            self.db.execute('UPDATE working_store SET body=? WHERE sid=?',
                            (json.dumps(ws, ensure_ascii=False, separators=(',', ':')), sid))
        g = self._global_working_store()
        g['revision'] = int(g.get('revision', 0)) + 1
        g['forgotten_through'] = max(int(g.get('forgotten_through', 0) or 0), through)
        self._save_global_working_store(g)
        return tomb_ws

    def open_rows_mode(self):
        """Inline host row_sets storage is retired; the separate file path remains until Phase 3."""
        return 'file'

    def rows_in_file(self):
        """Whether this run's rows are the Projector's (line R1's file mode): the mode its attach set on this store, or
        before that the one this open read. Then the store tracks no row touches (R1.10's first request)."""
        mode = getattr(self, 'rows_projection', None)
        return (self.rows_open_mode if mode is None else mode) == 'file'

    # @beacon[
    #   id=opc@Store.batch,
    #   slice_labels=opc-basic,opc-host-store,
    #   kind=ast,
    #   comment=Commit one outer transaction for events, effects and each dirty record; nested batches do not commit. Publish caches and counters after commit, call sync_hook with the outer deferred flag, then wake each changed Neon host once; rollback and sync-hook failure never publish a card wake.,
    # ]
    @contextmanager
    def batch(self, defer_sync=False):
        """Everything written inside is one transaction, committed when the outermost batch closes.

        Raw bytes are appended (and fsynced) by the caller before the index rows that point at them, so the
        ordering guarantee is unchanged; a crash before the commit leaves retained bytes that startup indexes as a
        ``raw_reconciliation_gap``. Session records are written once each, at the commit (``put('sessions')``
        inside a batch keeps the latest object), and enter the old path's inventory (:meth:`cached_sessions`, while
        one is held) and the kept last writes (``session_cache``) only after it. Any exception rolls the whole
        transaction back and re-raises: the caller declares the durability failure, and the bytes of that read become
        a gap once storage works again. The rollback also drops the inventory and the kept last writes, so the next
        read decodes the table as it now is. Cursors handed out inside a rolled-back batch are never reused
        (``seq_floor``). Row-health touches publish only after this commit; a rollback leaves their previously
        committed counters/maps untouched. The two derived writers hear the outcome the same way, commit or rollback:
        the Catalog by ``commit_hook``, the agenda by ``journal_commit_hook`` ([ap:NJTCZZ] item 2).

        Line R2 (contract [ap:GVRRGJ] R2.3): after those publications ``commit_seq`` counts the commit and
        ``sync_hook(deferred)`` runs, ``deferred`` being the outermost batch's ``defer_sync`` or an open
        :meth:`deferred` scope. With no hook installed (inline, today's host) the flag changes nothing. Under group
        sync ``record_filter(sid, record)`` answering False skips that record's write, its hook and its cache entry
        (R2.13: only volatile keys changed since its last write; the filter writes it within 250 ms).
        Changed Neon hosts wake once only after this outer commit and its sync hook succeed."""
        if self.depth:
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
            return
        self.depth = 1
        written = []
        try:
            yield
            for sid, record in self.dirty.items():
                if self.record_filter is not None and not self.record_filter(sid, record):
                    continue  # line R2 (R2.13): held, the table keeps its last write
                text = json.dumps(record, ensure_ascii=False)
                self.db.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (sid, text))
                if record.get('owner') == 'gone' or record.get('state') in ('exited', 'ended', 'closed'):
                    self._retire_generation_rows(sid, record.get('generation'))
                if self.record_hook is not None:
                    self.record_hook(sid, record, text)  # the Catalog's card, in this same transaction
                written.append((sid, text))
            self.db.commit()
        except BaseException:
            self.seq_floor = max(self.seq_floor, self.batch_high)
            self.forget_cached()
            try:
                self.db.rollback()
            except sqlite3.Error:
                pass
            if self.commit_hook is not None:
                self.commit_hook(False)
            if self.journal_commit_hook is not None:
                self.journal_commit_hook(False)  # the agenda: nothing this transaction derived is believed
            raise
        else:
            if self.commit_hook is not None:
                self.commit_hook(True)
            if self.journal_commit_hook is not None:
                self.journal_commit_hook(True)  # the agenda: what this transaction derived is now its own
            self.cache_sessions(written)
            if self._rows_counters is not None:
                try:
                    self._rows_counters.update(self.rows_changed, self.rows_deleted)
                except Exception:
                    self._rows_counters = None  # committed SQL is truth; recount on the next read
            self.commit_seq += 1
            if self.sync_hook is not None:
                self.sync_hook(defer_sync or self.defer > 0)  # outside the try: an error here is no rollback
            if self.agy_card_hook is not None:
                for host_uuid in sorted(getattr(self, 'agy_wakes', ())):
                    self.agy_card_hook(host_uuid)
        finally:
            self.depth, self.batch_high = 0, 0
            self.dirty.clear()
            self.rows_changed.clear()
            self.rows_deleted.clear()
            if hasattr(self, 'agy_wakes'):
                self.agy_wakes.clear()

    def commit(self):
        if not self.depth:
            self.db.commit()
            self.commit_seq += 1
            if self.sync_hook is not None:
                self.sync_hook(self.defer > 0)

    @contextmanager
    def deferred(self):
        """Line R2 (R2.3 seam 4): unbatched commits and batches inside are deferred: their sync is the Syncer's cycle,
        and whoever acknowledges them waits at its barrier first. Never open across an await."""
        self.defer += 1
        try:
            yield
        finally:
            self.defer -= 1

    # @beacon[
    #   id=opc@Store.forget_batch,
    #   slice_labels=opc-basic,opc-rows,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Delete exact owner rows in indexed 64-rowid steps within existing row and time budgets, including typed Neon control evidence with direct records_version accounting; preserve session tombstones and indexed forgotten-session observation cleanup.,
    # ]
    def forget_batch(self, table, sid, limit=2000):
        """One committed deletion slice; the caller yields before asking for another.

        Small indexed rowid steps with a 2 ms work budget leave room for FULL-sync commit inside the 20 ms
        slice target. Return the actual transaction time too, including that commit;
        the worker reduces its next row budget after a slow slice. No replay, second
        connection, history recounts, or transaction spanning an await.

        Keep sid equality in the LIMIT subquery, NOT redundantly on the outer
        DELETE: with a composite sid index SQLite otherwise scans all 13.48 M
        empty-sid diagnostics even when deleting a single selected rowid.

        ``sid`` names the owner in each table's own terms: a Claude native sid for ``FORGET_TABLES``; an Antigravity
        host_uuid for ``NEON_FORGET_TABLES`` (the session tombstone and version stay); the owner's execution id (``'cc-' + sid``) for
        ``observations``, read through ``observations_by_owner`` (P4 rev 2.7 §12 piece 2).
        """
        if table in FORGET_TABLES:
            where = 'sid=?'
        elif table in NEON_FORGET_TABLES:
            where = 'host_uuid=?'
        elif table == 'observations' and self.observations_indexed:
            where = f"sid='' AND {OBSERVATION_OWNER}=?"
        else:
            raise ValueError('unsupported forget table')
        if self.depth:
            raise RuntimeError('forget requires its own Store.batch')
        if not sid and table not in FORGET_TABLES:
            raise ValueError('forget names no owner')  # '' is the junk job's, and only for Claude's row tables
        limit = min(max(int(limit), 1), 2000)
        started, deleted = time.monotonic(), 0
        with self.batch(defer_sync=table in NEON_FORGET_TABLES):  # every Neon write is deferred (part 1 R5)
            while deleted < limit:
                step = min(64, limit - deleted)
                if sid and table == 'events' and self._rows_counters is not None:
                    previous = self._rows_counters.states.get(sid)
                    if previous is not None:
                        removed = self.db.execute('SELECT seq FROM events WHERE rowid IN '
                            '(SELECT rowid FROM events WHERE sid=? LIMIT ?)', (sid, step)).fetchall()
                        self.rows_deleted[sid] = self.rows_deleted.get(sid, 0) + sum(r[0] > previous[1] for r in removed)
                changed = self.db.execute(f'DELETE FROM {table} WHERE rowid IN '
                    f'(SELECT rowid FROM {table} WHERE {where} LIMIT ?)', (sid, step)).rowcount
                deleted += changed
                if changed < step or time.monotonic() - started >= .002:
                    break
            if deleted and table in ('agy_sends', 'agy_sources', 'agy_delivery', 'agy_live'):
                self.db.execute('UPDATE agy_versions SET records_version=records_version+? WHERE host_uuid=?',
                                (deleted, sid))
        return deleted, (time.monotonic() - started) * 1000

    def get(self, table, sid, key=None):
        if table == 'receipts':
            return self.get_receipt(sid, key)
        if table == 'escalations':
            return self.incident(sid, key)
        if table == 'sessions':
            if sid in self.dirty:
                return json.loads(json.dumps(self.dirty[sid], ensure_ascii=False))
            # A bad TEXT cell must fail here, not in sqlite's implicit UTF-8 conversion while an
            # inventory is being fetched. decode_session is also strict for BLOB-stored UTF-16 JSON.
            row = self.db.execute('SELECT CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()
            return self.decode_session(row[0]) if row else None
        else:
            column = 'mid' if table == 'receipts' else 'rid'
            row = self.db.execute(f'SELECT body FROM {table} WHERE sid=? AND {column}=?',
                                  (sid, key)).fetchone()
        if not row:
            return None
        parsed = json.loads(row[0])
        return parsed

    # @beacon[
    #   id=opc@Store.seed_agy_versions,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Seed indexed Neon versions once from typed session launch columns without rewriting control rows or Claude tables; historical last-write times remain unknown until an execution is actually written.,
    # ]
    def seed_agy_versions(self):
        """Index pre-feed executions once; their historical last-write time is unknown, not now."""
        if self.db.execute("SELECT 1 FROM agy_meta WHERE key='seeded'").fetchone():
            return
        from .catalog.rules import socket_core
        version = max(self.agy_version(), self.db.execute(
            'SELECT COALESCE(MAX(version),0) FROM agy_versions').fetchone()[0])
        for sid, program, socket, parent in self.db.execute(
                'SELECT host_uuid,program,socket,parent FROM agy_sessions AS s '
                'WHERE NOT EXISTS (SELECT 1 FROM agy_versions AS v WHERE v.host_uuid=s.host_uuid) ORDER BY host_uuid'):
            version += 1
            self.db.execute('INSERT INTO agy_versions(host_uuid,version,updated_at,program,socket,parent) '
                            'VALUES (?,?,?,?,?,?)',
                             (sid, version, None, program, socket_core(socket), parent))
        self.db.execute("UPDATE agy_meta SET value=? WHERE key='version'", (str(version),))
        self.db.execute("INSERT INTO agy_meta VALUES ('seeded','1')")

    # @beacon[
    #   id=opc-neon-host@Store.agy_control_schema,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=In one explicit Store.batch transaction create five typed Neon control tables, transfer only surviving control rows with canonical states and exact Send packing, verify each kind count, remove legacy version triggers and directly drop agy_records; dead native bodies are never decoded or migrated.,
    # ]
    def agy_control_schema(self):
        """The direct v1 cutover is all-or-nothing, including DDL and count verification."""
        legacy = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agy_records'").fetchone() is not None
        with self.batch(defer_sync=True):
            self.db.execute('BEGIN')
            self.db.execute(f'''CREATE TABLE IF NOT EXISTS agy_sessions(
                host_uuid TEXT PRIMARY KEY, execution_id TEXT NOT NULL, native_session_id TEXT,
                native_tier_name TEXT, role TEXT,
                state TEXT NOT NULL CHECK(state IN {host_enums.sql_in(host_enums.AGY_EXECUTION_STATES)}),
                owner TEXT, model TEXT, effort TEXT, agent TEXT, program TEXT, socket TEXT, parent TEXT,
                run_dir TEXT, forgotten INTEGER NOT NULL DEFAULT 0 CHECK(forgotten IN (0,1)),
                first_launched_at REAL, labels_json TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(labels_json)),
                body_json TEXT NOT NULL CHECK(json_valid(body_json)))''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS agy_sends(
                host_uuid TEXT NOT NULL, message_uuid TEXT NOT NULL, generation INTEGER NOT NULL,
                accepted_at REAL NOT NULL, status TEXT NOT NULL,
                write_intent INTEGER NOT NULL DEFAULT 0 CHECK(write_intent IN (0,1)),
                original TEXT NOT NULL, submitted TEXT NULL, body_sha256 TEXT NOT NULL,
                stamp_sender_kind TEXT, consumption_step INTEGER,
                consumed INTEGER NOT NULL DEFAULT 0 CHECK(consumed IN (0,1)),
                completed INTEGER NOT NULL DEFAULT 0 CHECK(completed IN (0,1)),
                body_json TEXT NOT NULL CHECK(json_valid(body_json)), PRIMARY KEY(host_uuid,message_uuid))''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS agy_sources(
                host_uuid TEXT NOT NULL, generation INTEGER NOT NULL, native_session_id TEXT,
                path TEXT, artifact_root TEXT, offset INTEGER NOT NULL DEFAULT 0,
                prefix_sha256 TEXT, tail_sha256 TEXT, last_step INTEGER, file_identity TEXT,
                pending INTEGER NOT NULL DEFAULT 0, prefix_ok INTEGER NOT NULL DEFAULT 1,
                reconciled INTEGER NOT NULL DEFAULT 0, continuity_lost INTEGER NOT NULL DEFAULT 0,
                reason TEXT, attached_prior_offset INTEGER, attached_prior_last_step INTEGER,
                last_model_invocation_json TEXT NULL
                    CHECK(last_model_invocation_json IS NULL OR json_valid(last_model_invocation_json)),
                body_json TEXT NOT NULL CHECK(json_valid(body_json)), PRIMARY KEY(host_uuid,generation))''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS agy_delivery(
                host_uuid TEXT NOT NULL, result_id TEXT NOT NULL, generation INTEGER NOT NULL,
                native_session_id TEXT, step_index INTEGER, tool_call_id TEXT, route TEXT, state TEXT,
                completion_cursor TEXT, artifact_path TEXT, source_bytes INTEGER, source_sha256 TEXT,
                observation_pending INTEGER NOT NULL DEFAULT 0,
                body_json TEXT NOT NULL CHECK(json_valid(body_json)), PRIMARY KEY(host_uuid,result_id))''')
            self.db.execute('''CREATE TABLE IF NOT EXISTS agy_live(
                host_uuid TEXT NOT NULL, generation INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('control','hook','hook_sha','batch','call')),
                record_key TEXT NOT NULL, body_json TEXT NOT NULL CHECK(json_valid(body_json)),
                PRIMARY KEY(host_uuid,generation,kind,record_key))''')
            for sql in (
                'CREATE INDEX IF NOT EXISTS agy_sessions_by_role ON agy_sessions(role,host_uuid)',
                "CREATE INDEX IF NOT EXISTS agy_sessions_by_startup ON agy_sessions(host_uuid) "
                "WHERE forgotten=0 AND (COALESCE(owner,'')!='gone' OR state IN ('closing','setup_failed'))",
                'CREATE INDEX IF NOT EXISTS agy_receipts_by_acceptance '
                'ON agy_sends(host_uuid,accepted_at,message_uuid)',
            ):
                self.db.execute(sql)
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(agy_versions)')}
            if 'records_version' not in columns:
                self.db.execute('ALTER TABLE agy_versions ADD COLUMN records_version INTEGER NOT NULL DEFAULT 0')
            if legacy:
                expected = {kind: 0 for kind in AGY_KINDS}
                # Never SELECT or decode native rows. Control generations are admitted by the session owner.
                sessions = {}
                for sid, key, raw in self.db.execute(
                        "SELECT host_uuid,record_key,body FROM agy_records WHERE kind='execution' AND record_key=''"):
                    body = json.loads(raw)
                    sessions[sid] = body
                    self._agy_insert(agy_control.encode('execution', sid, key, body))
                    expected['execution'] += 1
                for kind in AGY_KINDS:
                    if kind == 'execution':
                        continue
                    for sid, key, raw in self.db.execute(
                            'SELECT host_uuid,record_key,body FROM agy_records WHERE kind=?', (kind,)):
                        body = json.loads(raw)
                        session = sessions.get(sid, {})
                        if kind in agy_control.LIVE_KINDS and sid not in sessions:
                            continue
                        item = agy_control.encode(kind, sid, key, body, generation=session.get('generation'))
                        if kind in agy_control.LIVE_KINDS and not self._agy_live_current(session, item.cols['generation']):
                            continue
                        self._agy_insert(item)
                        expected[kind] += 1
                self._agy_verify_transfer(expected)
                for suffix in ('insert', 'update', 'delete'):
                    self.db.execute(f'DROP TRIGGER IF EXISTS agy_records_version_{suffix}')
                self.db.execute('DROP TABLE agy_records')

    def _agy_verify_transfer(self, expected):
        """Verify each surviving source kind against its destination in the same transfer transaction."""
        for kind, count in expected.items():
            table = agy_control.TABLES[kind]
            where, args = (' WHERE kind=?', (kind,)) if kind in agy_control.LIVE_KINDS else ('', ())
            actual = self.db.execute(f'SELECT COUNT(*) FROM {table}{where}', args).fetchone()[0]
            if actual != count:
                raise ValueError(f'Neon control transfer count mismatch for {kind}: source {count}, target {actual}')

    @staticmethod
    def _agy_live_current(session, generation):
        """Only the open active generation retains callback and call bindings."""
        return (not session.get('forgotten') and session.get('owner') != 'gone'
                and session.get('state') not in ('closed', 'ended', 'exited')
                and generation == (session.get('generation') or generation))

    def _agy_insert(self, item):
        """One prepared typed row; callers own the transaction and version accounting."""
        columns = agy_control.COLUMNS[item.kind]
        table = agy_control.TABLES[item.kind]
        self.db.execute(f"INSERT OR REPLACE INTO {table} ({','.join(columns)}) "
                        f"VALUES ({','.join('?' for _ in columns)})",
                        [item.cols[column] for column in columns])

    def agy_forgotten_schema(self):
        """``agy_backfill.forgotten`` (P4 rev 2.7 §6.1 N1.2; P1 §5.4 and §5.7 by seam 7): an additive column, 1 for an
        execution whose forget was admitted, so the publisher's backfill, the kept order's rebuild and the rollback's
        re-marking skip it. An older store gains it with 0."""
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(agy_backfill)')}
        if 'forgotten' not in columns:
            self.db.execute('ALTER TABLE agy_backfill ADD COLUMN forgotten INTEGER NOT NULL DEFAULT 0')

    # @beacon[
    #   id=opc@Store.agy_order_schema,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Replace legacy order keys with byte ranges and seed missing invocation scalars from typed agy_sources and verified files once at startup; never query the dropped body table and retain epoch and identity uniqueness for atomic rebuilds.,
    # ]
    def agy_order_schema(self):
        """Admit the byte index and verified scalar cache before runtime readers start."""
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(agy_event_order)')}
        if 'offset' not in columns:
            self.db.execute('ALTER TABLE agy_event_order RENAME TO agy_event_order_v1')
            self.db.execute('''CREATE TABLE agy_event_order(
                host_uuid TEXT NOT NULL, epoch INTEGER NOT NULL, ord INTEGER NOT NULL, conversation INTEGER NOT NULL,
                native_session_id TEXT NOT NULL, step_index INTEGER NOT NULL, generation INTEGER NOT NULL,
                offset INTEGER NOT NULL, end INTEGER NOT NULL, type TEXT, source TEXT, status TEXT,
                PRIMARY KEY(host_uuid,epoch,ord), UNIQUE(host_uuid,epoch,native_session_id,step_index))''')
            for row in self.db.execute(
                    'SELECT host_uuid,epoch,ord,conversation,native_session_id,step_index,generation,cursor '
                    'FROM agy_event_order_v1'):
                try:
                    parts = str(row[7]).split(':')
                    start, end = int(parts[1]), int(parts[2])
                except (IndexError, ValueError):
                    start, end = 0, 0
                self.db.execute('INSERT INTO agy_event_order VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                                (*row[:7], start, end, None, None, None))
            self.db.execute('DROP TABLE agy_event_order_v1')
        if self.db.execute("SELECT 1 FROM agy_meta WHERE key='byte_order'").fetchone():
            return
        from . import agy_context
        # These are surviving source/control rows, not the dead native body inventory.
        sources = self.db.execute(
            f"SELECT {','.join(agy_control.COLUMNS['source'])} FROM agy_sources").fetchall()
        for typed in sources:
            sid, generation = typed['host_uuid'], typed['generation']
            source = agy_control.decode('source', typed)
            if type(generation) is not int or not source.get('path') or not source.get('native_session_id'):
                continue
            record = self.agy_get('execution', sid) or {}
            record = {**record, 'host_uuid': sid, 'generation': generation,
                      'native_session_id': source['native_session_id']}
            entries = agy_context.native_entries_range(self, record, include_prior_generations=True)
            latest = None
            for entry in entries:
                row = entry['normalized']
                self.db.execute(
                    'UPDATE agy_event_order SET offset=?,end=?,type=?,source=?,status=? '
                    'WHERE host_uuid=? AND generation=? AND native_session_id=? AND step_index=?',
                    (entry['offset'], entry['end'], row['type'], row['source'], entry['status'],
                     sid, entry['generation'], entry['native_session_id'], row['step_index']))
                if (entry['generation'] == generation and row['type'] == 'PLANNER_RESPONSE'
                        and row['source'] == 'MODEL' and entry['status'] == 'DONE'):
                    latest = entry
            if latest is not None and source.get('last_model_invocation_json') is None:
                source['last_model_invocation_json'] = agy_context.invocation_scalar(latest)
                self._agy_insert(agy_control.encode('source', sid, generation, source))
                self.db.execute('UPDATE agy_versions SET records_version=records_version+1 WHERE host_uuid=?', (sid,))
                self.db.execute('UPDATE agy_backfill SET card=0 WHERE host_uuid=?', (sid,))
        self.db.execute("INSERT INTO agy_meta VALUES ('byte_order','1')")

    def observations_owner_index(self):
        """N2 piece 2 (P4 rev 2.7 §12): ``observations_by_owner``, a partial expression index on the owner session of
        the ``sid=''`` observations, so a forget deletes a session's rows by owner. Built once, by the first open that
        lacks it (one read of the table). A body SQLite cannot parse as JSON refuses the index; the store still opens,
        and the owner deletes are then not offered (``observations_indexed`` False) rather than scanned."""
        try:
            self.db.execute(f"CREATE INDEX IF NOT EXISTS observations_by_owner ON observations({OBSERVATION_OWNER}) "
                            "WHERE sid=''")
            self.observations_indexed, self.observations_index_error = True, None
        except sqlite3.OperationalError as error:
            self.observations_indexed, self.observations_index_error = False, str(error)[:200]

    def agy_records_version(self, host_uuid):
        """An execution's records_version (None for an execution with no versions row)."""
        row = self.db.execute('SELECT records_version FROM agy_versions WHERE host_uuid=?', (host_uuid,)).fetchone()
        return None if row is None else row[0]

    def agy_version(self):
        """The Antigravity store's complete-through head, independent of native event cursors."""
        return agy_reads.head(self.db)

    def mark_underived_agy(self):
        """Part 1 §5.7: a start that finds ``agy_meta.version`` above ``derived_version`` knows an older writer
        committed without derived rows (or this store predates them): every execution written since is marked for its
        card and its order, and the backfill publishes it. Marks persist across restarts."""
        derived = int(self.db.execute("SELECT value FROM agy_meta WHERE key='derived_version'").fetchone()[0])
        head = self.agy_version()
        if head > derived:
            # A forgotten execution's tombstone card stays as published and nothing rebuilds its order (N1.2).
            self.db.execute('INSERT INTO agy_backfill(host_uuid, card, ordered) SELECT host_uuid, 0, 0 FROM agy_versions '
                            'WHERE version>? ON CONFLICT(host_uuid) DO UPDATE SET card=0, ordered=0 '
                            'WHERE agy_backfill.forgotten=0', (derived,))
            self.db.execute("UPDATE agy_meta SET value=? WHERE key='derived_version'", (str(head),))

    # @beacon[
    #   id=opc@Store.agy_put,
    #   slice_labels=opc-claude-seats,opc-host-store,opc-neon-host,opc-data-map,
    #   kind=ast,
    #   comment=Pack one surviving Neon control row through the typed write-on-change funnel; equal values make no commit, changed values share one host version and card mark, and closed generations immediately lose their live bindings with direct records_version accounting.,
    # ]
    def agy_put(self, kind, host_uuid, body, key=''):
        """Write one typed control dictionary through the observer's no-op-aware batch funnel."""
        if kind not in AGY_KINDS:
            raise ValueError('unsupported Antigravity record kind')
        key = str(key)
        session = body if kind == 'execution' else self.agy_get('execution', host_uuid) or {}
        return self.agy_put_encoded([agy_control.encode(kind, host_uuid, key, body,
                                                       generation=session.get('generation'))])

    # @beacon[
    #   id=opc@Store.agy_put_encoded,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Apply prepared typed control puts in one deferred transaction after canonical no-op preflight; preserve intra-frame rewrites, one +K feed bump and one card update per changed host, and bump records_version directly per changed row without triggers or native-body writes.,
    # ]
    def agy_put_encoded(self, puts, *, order=()):
        """One prepared frame, with direct version accounting and no commit for an unchanged frame."""
        return self._agy_write_batch(puts, order=order)

    def _agy_write_batch(self, items, *, order=()):
        """Preflight typed changes, retaining A→B→A order and the WO-4 zero-commit no-op."""
        current, effective, hosts = {}, [], {}
        sessions = {}
        for item in items:
            item = item if isinstance(item, host_enums.AgyEncodedPut) else host_enums.AgyEncodedPut(*item)
            if item.kind not in AGY_KINDS:
                raise ValueError('unsupported Antigravity record kind')
            if item.cols is None:
                if item.host_uuid not in sessions:
                    sessions[item.host_uuid] = self.agy_get('execution', item.host_uuid) or {}
                item = agy_control.encode(item.kind, item.host_uuid, item.key, json.loads(item.text),
                                          generation=sessions[item.host_uuid].get('generation'))
            if item.kind == 'execution':
                sessions[item.host_uuid] = {name: item.cols[name] for name in ('owner', 'state', 'forgotten')}
                sessions[item.host_uuid]['generation'] = item.cols.get('_generation')
            elif item.kind in agy_control.LIVE_KINDS:
                if item.host_uuid not in sessions:
                    sessions[item.host_uuid] = self.agy_get('execution', item.host_uuid) or {}
                if not self._agy_live_current(sessions[item.host_uuid], item.cols['generation']):
                    continue
            identity = (item.kind, item.host_uuid, item.key)
            if identity not in current:
                current[identity] = agy_reads.record_text(self.db, *identity)
            if current[identity] == item.text:
                continue
            current[identity] = item.text
            effective.append(item)
            if item.kind == 'execution' and item.key == '' and item.facts is not None:
                hosts[item.host_uuid] = item.facts
            else:
                hosts.setdefault(item.host_uuid, None)
        if not effective:
            return 0
        with self.batch(defer_sync=True):
            self.db.execute("UPDATE agy_meta SET value=CAST(value AS INTEGER)+? WHERE key='version'", (len(hosts),))
            end = self.agy_version()
            for offset, (host_uuid, facts) in enumerate(hosts.items(), 1):
                version = end - len(hosts) + offset
                if facts is not None:
                    program, socket, parent = facts
                    self.db.execute(
                        'INSERT INTO agy_versions(host_uuid,version,updated_at,program,socket,parent) VALUES (?,?,?,?,?,?) '
                        'ON CONFLICT(host_uuid) DO UPDATE SET version=excluded.version, updated_at=excluded.updated_at, '
                        'program=excluded.program, socket=excluded.socket, parent=excluded.parent',
                        (host_uuid, version, time.time(), program, socket, parent))
                else:
                    self.db.execute('INSERT INTO agy_versions(host_uuid,version) VALUES (?,?) '
                                    'ON CONFLICT(host_uuid) DO UPDATE SET version=excluded.version', (host_uuid, version))
                self.db.execute('INSERT INTO agy_backfill(host_uuid,card,ordered,order_epoch) VALUES (?,0,1,1) '
                                'ON CONFLICT(host_uuid) DO UPDATE SET card=0', (host_uuid,))
            for item in effective:
                self._agy_insert(item)
                self.db.execute('UPDATE agy_versions SET records_version=records_version+1 WHERE host_uuid=?',
                                (item.host_uuid,))
            for host_uuid, fact in order:
                self._agy_order_put(host_uuid, fact[3], fact)
            for host_uuid, session in sessions.items():
                if host_uuid in hosts:
                    generation = session.get('generation')
                    if not self._agy_live_current(session, generation):
                        self._agy_retire_live(host_uuid, generation)
                    if generation is not None:
                        deleted = self.db.execute(
                            'DELETE FROM agy_live WHERE host_uuid=? AND generation!=?',
                            (host_uuid, generation)).rowcount
                        if deleted:
                            self.db.execute('UPDATE agy_versions SET records_version=records_version+? WHERE host_uuid=?',
                                            (deleted, host_uuid))
            self.db.execute("UPDATE agy_meta SET value=? WHERE key='derived_version'", (str(end),))
            self.agy_wakes.update(hosts)
        return len(effective)

    def agy_retire(self, host_uuid, rows):
        """Delete ``rows`` (``(kind, record_key)``) of one execution: P4 rev 2.8 §6.1 N1.1's closure point. Only the
        four retired kinds (never an execution, receipt, source or result row, never an ``agy_events``
        row), and only inside the caller's batch, the one that carries the record's ``retired`` coverage, so a delete
        never commits without it. ``records_version`` moves directly; no card is marked (no card reads
        these kinds)."""
        if not self.depth:
            raise RuntimeError('the closure point deletes inside the batch that carries its coverage')
        deleted = 0
        for kind, key in rows:
            if kind not in agy_reads.CLOSURE_KINDS:
                raise ValueError('the closure point retires hook, hook_sha, batch and control rows only')
            deleted += self.db.execute('DELETE FROM agy_live WHERE kind=? AND host_uuid=? AND record_key=?',
                                        (kind, host_uuid, str(key))).rowcount
        if deleted:
            self.db.execute('UPDATE agy_versions SET records_version=records_version+? WHERE host_uuid=?',
                            (deleted, host_uuid))
        return deleted

    def _agy_retire_live(self, host_uuid, generation):
        """Immediate generation-exit wipe, inside the execution write's own transaction."""
        deleted = self.db.execute('DELETE FROM agy_live WHERE host_uuid=? AND generation=?',
                                  (host_uuid, generation)).rowcount
        if deleted:
            self.db.execute('UPDATE agy_versions SET records_version=records_version+? WHERE host_uuid=?',
                            (deleted, host_uuid))
        return deleted

    # @beacon[
    #   id=opc-neon-host@Store.agy_index_entries,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Append native byte-range facts only inside the observation's transaction; typed source and execution puts own version and card accounting, and no native text or body record is stored.,
    # ]
    def agy_index_entries(self, host_uuid, entries):
        """Append only native byte facts; source and execution puts own the observation's version."""
        facts = [fact for entry in entries if (fact := agy_order_facts(entry)) is not None]
        if facts:
            with self.batch(defer_sync=True):
                for fact in facts:
                    self._agy_order_put(host_uuid, fact[3], fact)

    def _agy_order_put(self, host_uuid, key, facts):
        """Index one native identity and byte range in its write's transaction, never a text body.

        The first source generation keeps an identity. Out-of-order ranges mark the existing
        epoch rebuild owed; readers keep the current epoch until that atomic flip."""
        if facts is None:
            return  # a body without order facts (agy_order_facts) has no place in the conversation
        generation, native, step, cursor = facts[:4]
        start, end, kind, source, status = facts[4:] if len(facts) > 4 else (0, 0, None, None, None)
        epoch = agy_reads.order_state(self.db, host_uuid)[1]
        if not epoch:
            return
        held = agy_reads.order_identity(self.db, host_uuid, epoch, native, step)
        if held is not None:
            if (held[0], held[1]) > (generation, f'{generation}:{start}:{end}'):
                self.db.execute(
                    'UPDATE agy_event_order SET generation=?,offset=?,end=?,type=?,source=?,status=? '
                    'WHERE host_uuid=? AND epoch=? AND native_session_id=? AND step_index=?',
                    (generation, start, end, kind, source, status, host_uuid, epoch, native, step))
                self.db.execute('UPDATE agy_backfill SET ordered=0 WHERE host_uuid=?', (host_uuid,))
            return  # The earlier source replaces only byte metadata, never a body or an ordinal.
        last = agy_reads.order_last(self.db, host_uuid, epoch)
        conversation = agy_reads.order_conversation(self.db, host_uuid, epoch, native)
        if last is None:
            conversation, in_order = 0, True
        elif conversation is None:
            # A new native session: its first appearance follows every row only from a later generation.
            conversation, in_order = agy_reads.order_next_conversation(self.db, host_uuid, epoch), generation > last[4]
        else:
            # The same session as the last row, a later step, no older generation: its first key is unchanged.
            in_order = native == last[2] and step > last[3] and generation >= last[4]
        self.db.execute('INSERT OR IGNORE INTO agy_event_order VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        (host_uuid, epoch, 0 if last is None else last[0] + 1, conversation, native, step, generation,
                         start, end, kind, source, status))
        if not in_order:
            self.db.execute('UPDATE agy_backfill SET ordered=0 WHERE host_uuid=?', (host_uuid,))

    # @beacon[
    #   id=opc-neon-host@Store.agy_order_rebuild,
    #   slice_labels=opc-neon-host,opc-host-store,
    #   kind=ast,
    #   comment=Rebuild the body-free byte index in bounded epoch batches from metadata planned off the loop; catch up only appended current-epoch identities, then atomically flip order_epoch and schedule qualification. Native bodies are never read or copied, and old or interrupted epochs remain sweepable.,
    # ]
    def agy_order_rebuild(self, host_uuid, plan=None, delta=None):
        """One bounded step of ``host_uuid``'s body-free byte order, on the loop. ``plan``
        (``agy_reads.order_plan``, computed off the loop) starts a build; ``delta`` (``agy_reads.order_delta``) hands
        over a catch-up the flip found too large for one transaction. Answers ``'building'`` (call again next
        tick), ``'delta'`` (compute the delta off the loop and pass it), ``'flipped'``, ``'refused'`` (a row arrived
        that sorts before the new epoch's end: start again from a new snapshot) or ``'idle'`` (no build). A forgotten
        execution (P4 N1.2) is never rebuilt: a plan computed before its forget is dropped here, ``'idle'``."""
        started = time.monotonic()
        forgotten = self.db.execute('SELECT forgotten FROM agy_backfill WHERE host_uuid=?', (host_uuid,)).fetchone()
        if forgotten is not None and forgotten[0]:
            self.order_builds.pop(host_uuid, None)
            return 'idle'
        if plan is not None:
            self.order_builds[host_uuid] = OrderBuild(host_uuid, plan)
        build = self.order_builds.get(host_uuid)
        if build is None:
            return 'idle'
        if delta is not None:
            build.delta, build.delta_mark = deque(delta[0]), delta[1]
        if build.rows:
            written = 0
            with self.deferred(), self.batch():
                self._order_begin(build)
                # At most ORDER_BATCH rows, and fewer when the step nears its time budget (at least one row).
                while build.rows and written < ORDER_BATCH and (
                        not written or time.monotonic() - started < ORDER_STEP_S):
                    fact = build.rows.popleft()
                    self._order_insert(build, [(build.conversations[fact.native][0], fact)])
                    written += 1
            return self._order_step('batch', host_uuid, build.epoch, written, started, 'building')
        if build.delta:
            chunk = [build.delta.popleft() for _ in range(min(ORDER_BATCH, len(build.delta)))]
            accepted = self._order_accept(build, chunk)
            if accepted is None:
                return self._order_refuse(build, started)
            with self.deferred(), self.batch():
                self._order_begin(build)
                self._order_insert(build, accepted)
            agy_reads.schedule_scan(build.schedule, chunk)
            if not build.delta:
                build.mark, build.delta = build.delta_mark, None
            return self._order_step('batch', host_uuid, build.epoch, len(accepted), started, 'building')
        # The flip: the native rows written since the mark, in canonical order, in one small transaction.
        facts = agy_reads.native_facts(self.db, host_uuid, after=build.mark, limit=ORDER_BATCH + 1)
        if len(facts) > ORDER_BATCH:
            return self._order_step('delta', host_uuid, build.epoch, 0, started, 'delta')
        facts.sort(key=lambda fact: fact.canonical)
        accepted = self._order_accept(build, facts)
        if accepted is None:
            return self._order_refuse(build, started)
        agy_reads.schedule_scan(build.schedule, facts)
        old = agy_reads.order_state(self.db, host_uuid)[1]
        with self.deferred(), self.batch():
            self._order_begin(build)
            self._order_insert(build, accepted)
            self.db.execute('UPDATE agy_backfill SET order_epoch=?, building_epoch=NULL, ordered=1, schedule=? '
                            'WHERE host_uuid=?', (build.epoch, agy_reads.schedule_text(build.schedule), host_uuid))
        del self.order_builds[host_uuid]
        if old and old != build.epoch:
            self.order_strays.append((host_uuid, old))  # the old epoch is deleted in batches by the sweep
        return self._order_step('flip', host_uuid, build.epoch, len(accepted), started, 'flipped')

    def _order_step(self, kind, host_uuid, epoch, rows, started, state):
        self.order_steps.append({'kind': kind, 'host_uuid': host_uuid, 'epoch': epoch, 'rows': rows,
                                 'ms': (time.monotonic() - started) * 1000})
        return state

    def _order_begin(self, build):
        """In a build's first transaction: allocate its epoch past every epoch the execution holds, and name it in
        ``agy_backfill.building_epoch`` (a crash then shows the build as interrupted)."""
        if build.epoch is not None:
            return
        _, current, building = agy_reads.order_state(self.db, build.host_uuid)
        held = agy_reads.order_epochs(self.db, build.host_uuid)
        build.epoch = max([current or 0, building or 0, *held]) + 1
        self.db.execute('INSERT INTO agy_backfill(host_uuid, card, ordered, building_epoch) VALUES (?,1,0,?) '
                        'ON CONFLICT(host_uuid) DO UPDATE SET building_epoch=excluded.building_epoch',
                        (build.host_uuid, build.epoch))
        if building and building != build.epoch:
            self.order_strays.append((build.host_uuid, building))

    def _order_insert(self, build, rows):
        """Append ``[(conversation, fact)]`` to the build's epoch, ``ord`` continuing."""
        for conversation, fact in rows:
            self.db.execute('INSERT OR IGNORE INTO agy_event_order VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                            (build.host_uuid, build.epoch, build.next_ord, conversation, fact.native, fact.step,
                             fact.generation, fact.offset, fact.end, fact.kind, fact.source, fact.status))
            build.next_ord, build.last = build.next_ord + 1, (conversation, fact.step)

    def _order_accept(self, build, facts):
        """The catch-up's check, in canonical order: ``[(conversation, fact)]`` to append when every row that is not
        already held sorts after the new epoch's last row (and keeps every conversation's first appearance), else
        None. A row whose identity the epoch holds is skipped when the held row is the first source, else refused."""
        accepted, added, last = [], {}, build.last
        conversations = dict(build.conversations)
        for fact in facts:
            identity = (fact.native, fact.step)
            held = added.get(identity) or (
                agy_reads.order_identity(self.db, build.host_uuid, build.epoch, fact.native, fact.step)
                if build.epoch is not None else None)
            if held is not None:
                if (held[0], held[1]) > (fact.generation, fact.cursor):
                    return None
                continue
            known = conversations.get(fact.native)
            if known is None:
                if conversations and fact.canonical <= max(first for _, first in conversations.values()):
                    return None
                known = conversations[fact.native] = (len(conversations), fact.canonical)
            elif fact.canonical <= known[1]:
                return None
            if last is not None and (known[0], fact.step) <= last:
                return None
            accepted.append((known[0], fact))
            added[identity] = (fact.generation, fact.cursor)
            last = (known[0], fact.step)
        build.conversations = conversations
        return accepted

    def _order_refuse(self, build, started):
        """A catch-up row sorts before the new epoch's end: the build is dropped (its epoch swept), never renumbered in
        place; the backfill starts again from a new snapshot."""
        self.order_builds.pop(build.host_uuid, None)
        if build.epoch is not None:
            with self.deferred(), self.batch():
                self.db.execute('UPDATE agy_backfill SET building_epoch=NULL WHERE host_uuid=? AND building_epoch=?',
                                (build.host_uuid, build.epoch))
            self.order_strays.append((build.host_uuid, build.epoch))
        return self._order_step('refused', build.host_uuid, build.epoch, 0, started, 'refused')

    # @beacon[
    #   id=opc-neon-host@Store.agy_order_sweep,
    #   slice_labels=opc-neon-host,opc-host-store,
    #   kind=ast,
    #   comment=Delete one batch (at most 500 rows) of a kept-order epoch that is neither an execution's order_epoch nor its building_epoch; its first call (the start) finds every such epoch by indexed steps and treats a building_epoch no build in memory owns as interrupted, to be swept and rebuilt from the start.,
    # ]
    def agy_order_sweep(self):
        """One batch of the stray kept-order epochs ([ap:NQ6Z23] §6 R3, after a crash): old epochs after a flip,
        refused builds, and at the first call every epoch an execution holds beside its ``order_epoch`` and a live
        build's ``building_epoch``. Answers the rows deleted (0: nothing to sweep)."""
        started = time.monotonic()
        if not self.order_scanned:
            self.order_scanned = True
            interrupted = []
            for host_uuid, current, building in agy_reads.order_backfill_rows(self.db):
                live = self.order_builds.get(host_uuid)
                keep = {current, live.epoch if live is not None else None}
                if building is not None and (live is None or live.epoch != building):
                    interrupted.append(host_uuid)
                self.order_strays.extend((host_uuid, epoch) for epoch in agy_reads.order_epochs(self.db, host_uuid)
                                         if epoch not in keep)
            if interrupted:
                with self.deferred(), self.batch():
                    self.db.executemany('UPDATE agy_backfill SET building_epoch=NULL, ordered=0 WHERE host_uuid=?',
                                        [(host_uuid,) for host_uuid in interrupted])
        while self.order_strays:
            host_uuid, epoch = self.order_strays[0]
            _, current, building = agy_reads.order_state(self.db, host_uuid)
            if epoch in (current, building):
                self.order_strays.popleft()  # current again, or under construction: never swept
                continue
            rowids = agy_reads.order_epoch_rows(self.db, host_uuid, epoch, ORDER_BATCH)
            if not rowids:
                self.order_strays.popleft()
                continue
            with self.deferred(), self.batch():
                self.db.executemany('DELETE FROM agy_event_order WHERE rowid=?', [(rowid,) for rowid in rowids])
            self._order_step('sweep', host_uuid, epoch, len(rowids), started, None)
            return len(rowids)
        return 0

    def _agy_publish(self, host_uuid, body):
        """Inside the caller's transaction: ``body`` as ``host_uuid``'s card at a new ``agy_versions.version`` (P1's
        publication, as ``Runtime.store_card`` writes it), its mark cleared; a held ``changes`` wakes on it."""
        self.db.execute("UPDATE agy_meta SET value=CAST(value AS INTEGER)+1 WHERE key='version'")
        published = self.agy_version()
        self.db.execute('UPDATE agy_versions SET version=? WHERE host_uuid=?', (published, host_uuid))
        self.db.execute('INSERT OR REPLACE INTO agy_cards VALUES (?,?,?)',
                        (host_uuid, published, json.dumps(body, ensure_ascii=False)))
        self.db.execute("UPDATE agy_meta SET value=? WHERE key='derived_version'", (str(published),))
        self.db.execute('UPDATE agy_backfill SET card=1 WHERE host_uuid=?', (host_uuid,))
        return published

    # @beacon[
    #   id=opc-neon-host@Store.agy_forget_admit,
    #   slice_labels=opc-neon-host,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Single-transaction Neon forget admission: replaces the execution record with its tombstone (forgotten {at, decider, pending: true}), publishes its tombstone card at a new agy_versions.version, deletes its agy_event_order rows, marks agy_backfill.forgotten, and drops in-memory build state.,
    # ]
    def agy_forget_admit(self, host_uuid, record):
        """One transaction (P4 rev 2.7 §6.1 N1.2): ``record`` (already carrying ``forgotten``) written as the tombstone,
        its card republished from it, the kept order's rows deleted and the backfill row marked ``forgotten``. Answers
        the published version. The deleter removes everything else later, in batches."""
        if self.depth:
            raise RuntimeError('a forget admission is its own transaction')
        body = agy_reads.tombstone_card(record)
        with self.deferred(), self.batch(defer_sync=True):
            self.agy_put('execution', host_uuid, record)
            published = self._agy_publish(host_uuid, body)
            self.db.execute('DELETE FROM agy_event_order WHERE host_uuid=?', (host_uuid,))
            self.db.execute('UPDATE agy_backfill SET forgotten=1, card=1, ordered=1, building_epoch=NULL '
                            'WHERE host_uuid=?', (host_uuid,))
        self.order_builds.pop(host_uuid, None)
        self.order_strays = deque(item for item in self.order_strays if item[0] != host_uuid)
        return published

    # @beacon[
    #   id=opc-neon-host@Store.agy_forget_finish,
    #   slice_labels=opc-neon-host,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Finish Neon forget by deleting remaining typed control evidence, native hook pointers and byte indexes in one bounded batch; when empty, publish the completed session tombstone at a new version so History observes completion.,
    # ]
    def agy_forget_finish(self, host_uuid, record):
        """The deleter's last batch (N1.2): ``pending`` is cleared in the transaction that finds no row left. Answers
        True when it cleared it, False when rows were still there (they are deleted here; the deleter asks again).
        The same last batch ends the removal of a half restore (N1.3): ``record`` then drops ``reinstating``."""
        if self.depth:
            raise RuntimeError('a forget batch is its own transaction')
        with self.deferred(), self.batch(defer_sync=True):
            left = 0
            for table in NEON_FORGET_TABLES:
                deleted = self.db.execute(f'DELETE FROM {table} WHERE rowid IN '
                                         f'(SELECT rowid FROM {table} WHERE host_uuid=? LIMIT 64)', (host_uuid,)).rowcount
                left += deleted
                if deleted and table in ('agy_sends', 'agy_sources', 'agy_delivery', 'agy_live'):
                    self.db.execute('UPDATE agy_versions SET records_version=records_version+? WHERE host_uuid=?',
                                    (deleted, host_uuid))
            if left:
                return False
            self.agy_put('execution', host_uuid, record)
            self._agy_publish(host_uuid, agy_reads.tombstone_card(record))
        return True

    def agy_forgotten_pending(self):
        """The host_uuids of every tombstone whose forget is still ``pending`` (a start resumes each): the backfill
        rows marked ``forgotten``, then each execution's pending flag by one keyed read."""
        rows = self.db.execute('SELECT host_uuid FROM agy_backfill WHERE forgotten=1 ORDER BY host_uuid').fetchall()
        pending = []
        for (host_uuid,) in rows:
            record = self.agy_get('execution', host_uuid) or {}
            if (record.get('forgotten') or {}).get('pending'):
                pending.append(host_uuid)
        return pending

    def agy_file_put(self, path, data, *, exclusive=False, deferred=None):
        """The one seam for the files Delivery retains (its originals and manifests, [ap:NQ6Z23] §5.6). The file is
        immutable: an existing one must hold exactly these bytes (else ``ValueError``) and is left alone. With
        ``exclusive`` (the observer's apply, which reads no file) an existing file fails the create
        (``FileExistsError``), and the job is void. ``deferred`` (the host's Syncer; by default the one installed as
        ``group_files``, so a boundary's Delivery defers too: part 1 R5) defers the sync: under group sync its
        ``private_dir`` and ``private_file`` hand the folder and the file to the next log round, which syncs them
        before the log sync that covers the commit naming the file; outside a run they sync at once, as today. Answers
        True when it created the file."""
        path = Path(path)
        deferred = self.group_files if deferred is None else deferred
        make_dir, make_file = ((deferred.private_dir, deferred.private_file) if deferred is not None
                               else (private_dir, private_file))
        make_dir(path.parent)
        if not exclusive and path.exists():
            if path.read_bytes() != data:
                raise ValueError('immutable result artifact differs from its committed bytes')
            return False
        make_file(path, data)
        return True

    # @beacon[
    #   id=opc@Store.agy_raw_append,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Append a v1 Neon capture at its committed offset, syncing raw bytes before its index; hand a newly created parent directory to the running Syncer or fsync it inline when the hook declines.,
    # ]
    def agy_raw_append(self, path, offset, data):
        """Append a Neon transcript capture's committed bytes at ``offset`` ([ap:NQ6Z23] §5.6, the capture append):
        the file is cut to ``offset`` first, so a tail an uncommitted append left beyond the committed offset is
        never kept, then ``data`` is written. Its sync is the raw path's (:meth:`append_raw`, part 1 R5): the group
        raw hook hands the file to the next log round, which syncs it before the log sync that covers the commit
        naming these bytes; inline (no hook) it is fsynced here, as before. The caller has compared the capture up to
        ``offset``; this reads nothing."""
        path = Path(path)
        try:
            fd, created = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), True
        except FileExistsError:
            fd, created = os.open(path, os.O_WRONLY), False
        try:
            os.ftruncate(fd, offset)
            if data:
                os.pwrite(fd, data, offset)
            self.sync_raw(path, 'transcript', fd)
        finally:
            os.close(fd)
        if created:
            if self.created_hook is None or not self.created_hook(path.parent):
                sync_directory(path.parent)
            self.synced.add(path)

    def agy_get(self, kind, host_uuid, key=''):
        return agy_reads.get(self.db, kind, host_uuid, key)

    # @beacon[
    #   id=opc@Store.agy_records,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Read surviving typed Neon control rows through the shared exact decoder in rowid order; kind and optional owner constrain the table query, with no native-body kind or dropped-table fallback.,
    # ]
    def agy_records(self, kind, host_uuid=None):
        """Complete matching records or an explicit decode error; never a cropped inventory."""
        return agy_reads.records(self.db, kind, host_uuid)

    # @beacon[
    #   id=opc@Store.agy_event,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Append an independent Neon event with owner, generation and clock in a deferred batch (part 1 R5: its sync is the group round's, never inline); an enclosing batch owns its commit. These cursors never enter Claude events, row projection or the Claude forget table list.,
    # ]
    def agy_event(self, host_uuid, generation, kind, body=None, *, at=None):
        """Independent native cursors without feeding ACP frames to Claude's projector."""
        with self.batch(defer_sync=True):
            row = self.db.execute('INSERT INTO agy_events(host_uuid,generation,time,kind,body) VALUES (?,?,?,?,?)',
                                  (host_uuid, generation, time.time() if at is None else at, kind,
                                   json.dumps(body or {}, ensure_ascii=False)))
        return row.lastrowid

    # @beacon[
    #   id=opc@Store.put,
    #   slice_labels=opc-host-store,opc-data-map,
    #   kind=ast,
    #   comment=Write keyed surviving control state: compact exact receipts at one storage boundary, scope escalation updates by session and ID, coalesce batched sessions with closed-generation retirement, and preserve Catalog/agenda publication at the committed outcome; no dropped-table codec or dual write remains.,
    # ]
    def put(self, table, sid, body, key=None):
        if table == 'sessions' and self.depth:
            self.dirty[sid] = body  # written once, at the batch's commit
            return
        hook_body = body
        if table == 'receipts':
            data, sha = self._receipt_storage(body)
            self.db.execute(
                'INSERT INTO receipts(sid,mid,body,body_sha256,created_at) VALUES (?,?,?,?,?) '
                'ON CONFLICT(sid,mid) DO UPDATE SET body=excluded.body, body_sha256=excluded.body_sha256',
                (sid, key, data, sha, float(body.get('accepted_at') or body.get('time') or time.time())))
            self.commit()
            return
        if table == 'escalations':
            values = (body['category'], 'resolved' if body.get('resolved_at') is not None else 'open',
                      json.dumps(body, ensure_ascii=False), float(body['time']), body.get('resolved_at'))
            written = self.db.execute(
                'UPDATE escalations SET kind=?,status=?,detail_json=?,created_at=?,resolved_at=? WHERE id=? AND sid=?',
                (*values, key, sid))
            if not written.rowcount:
                self.db.execute('INSERT INTO escalations VALUES (?,?,?,?,?,?,?)', (key, sid, *values))
            self.commit()
            return
        data = json.dumps(body, ensure_ascii=False)
        if table != 'sessions':
            written = self.db.execute(f'INSERT OR REPLACE INTO {table} VALUES (?,?,?)', (sid, key, data))
            if self.journal_hook is not None:
                self.journal_hook(table, sid, key, hook_body, written.lastrowid)  # the agenda's entry, in this transaction
            try:
                self.commit()
            except BaseException:
                if self.journal_commit_hook is not None and not self.depth:
                    self.journal_commit_hook(False)  # inside a batch, the batch's own outcome tells the agenda
                raise
            if self.journal_commit_hook is not None and not self.depth:
                self.journal_commit_hook(True)
            return
        try:
            self.db.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (sid, data))
            if body.get('owner') == 'gone' or body.get('state') in ('exited', 'ended', 'closed'):
                self._retire_generation_rows(sid, body.get('generation'))
            if self.record_hook is not None:
                self.record_hook(sid, body, data)  # the Catalog's card, in this same transaction
            self.commit()
        except BaseException:
            self.forget_cached()  # what the table holds now is unknown here: the next read decodes it again
            if self.commit_hook is not None:
                self.commit_hook(False)
            raise
        if self.commit_hook is not None:
            self.commit_hook(True)
        self.cache_sessions([(sid, data)])

    @staticmethod
    def decode_session(text):
        """A session is a UTF-8 JSON object, never an invented replacement for damaged bytes."""
        record = json.loads(text.decode('utf-8') if isinstance(text, bytes) else text)
        if not isinstance(record, dict):
            raise ValueError('session record is not a JSON object')
        return record

    # @beacon[
    #   id=opc@Store.session_records,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Read session cells as bytes so one invalid UTF-8 or JSON value cannot fail an inventory; remember only its UUID/error in memory, omit it, and never write a replacement. Exact get remains strict.,
    # ]
    def session_records(self):
        """Decode inventory rows independently; unreadable_sessions is diagnostics, not record authority."""
        self.unreadable_sessions = {}
        for sid, raw in self.db.execute('SELECT sid, CAST(record AS BLOB) FROM sessions'):
            try:
                text = raw.decode('utf-8')
                record = self.decode_session(text)
            except (ValueError, TypeError, RecursionError) as error:
                self.unreadable_sessions[sid] = type(error).__name__
                continue
            yield sid, record, text

    def sessions(self):
        """Fresh decoded inventory, including the open batch, but no stand-ins for unreadable rows."""
        records = {sid: record for sid, record, _ in self.session_records()}
        records.update({sid: json.loads(json.dumps(record, ensure_ascii=False)) for sid, record in self.dirty.items()})
        return list(records.values())

    # @beacon[
    #   id=opc@Store.cached_sessions,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=The old list path's inventory (the oracle's): every decodable record in table order with the open batch overlaid, asked in production only while the Catalog is not serving (a first build, a repair after another writer; item 89 widened by 95). Filled by its first call through per-row byte decoding, never at open; damaged rows omitted untouched; then changed only by committed writes, dropped by a failed write, a rollback or drop_inventory; hand out fresh copies.,
    # ]
    def cached_sessions(self):
        """Every decodable session record as ``(sid, record, text)``: what :meth:`sessions` would decode, in the same
        order with the open batch overlaid. Undecodable rows remain untouched and named in unreadable_sessions.

        ``record`` is the inventory's own object (mid-batch, the writer's): choose with it, never change it or hand
        it out; ``Store.fresh(record, text)`` is the copy to hand out (``text``, its committed JSON, is None for a
        record the open batch has not written yet). This is the old path's whole-store read (the oracle, [ap:BQKQDF]
        89): production asks it only while the Catalog is not serving, never at open and never once it serves, and
        the host drops it then (:meth:`drop_inventory`). The first call fills it; after that only a committed record
        write changes it (:meth:`put`, :meth:`batch`), and a failed write or a rollback drops it so the next call
        decodes the table as it now is."""
        if self.inventory is None:
            self.inventory = {sid: (record, text) for sid, record, text in self.session_records()}
        if not self.dirty:
            return [(sid, record, text) for sid, (record, text) in self.inventory.items()]
        entries = dict(self.inventory)
        entries.update({sid: (record, None) for sid, record in self.dirty.items()})
        return [(sid, record, text) for sid, (record, text) in entries.items()]

    def drop_inventory(self):
        """Let go of the old path's inventory (the host's, once the Catalog serves): what is live stays in memory."""
        self.inventory = None

    def forget_cached(self):
        """After a failed write or a rollback, what the table holds is unknown here: the inventory is dropped (the next
        old-path read decodes the table again) and no last write stays kept (each is written once more)."""
        self.inventory = None
        if self.session_cache:
            self.session_cache = {}

    def keep_live(self):
        """Keep only the live sessions' last writes (``keep_record``, the host's live set): a session that ended or
        moved on leaves session_cache here, so it holds what is live, never what was."""
        keep, kept = self.keep_record, self.session_cache
        if keep is None or not kept:
            return
        for sid in [sid for sid in kept if not keep(sid)]:
            del kept[sid]

    def records_by_key(self, sids=None):
        """``(sid, record, text)`` for these sids (None: every record), each read by its key when its turn comes, in
        table order, kept nowhere: a record rewritten after its turn is not yielded again, one rewritten before it is
        yielded as it then is. The open batch's record is yielded as :meth:`get` gives it (``text`` None); a missing
        record is skipped, and an undecodable one is named in ``unreadable_sessions`` and skipped. Memory: the ids
        being walked, never their records."""
        if sids is None:
            ordered = [sid for (sid,) in self.db.execute('SELECT sid FROM sessions ORDER BY rowid')]
            found = set(ordered)
            ordered += [sid for sid in self.dirty if sid not in found]  # new in the open batch
        else:
            wanted, chosen = sorted(set(sids)), []
            for start in range(0, len(wanted), 500):
                part = wanted[start:start + 500]
                chosen.extend(tuple(row) for row in self.db.execute(
                    f"SELECT rowid, sid FROM sessions WHERE sid IN ({','.join('?' * len(part))})", part))
            ordered = [sid for _, sid in sorted(chosen)]
            listed = set(ordered)
            ordered += [sid for sid in wanted if sid in self.dirty and sid not in listed]  # new in the open batch
        for sid in ordered:
            if sid in self.dirty:
                yield sid, self.get('sessions', sid), None
                continue
            row = self.db.execute('SELECT CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()
            if row is None:
                continue
            try:
                text = row[0].decode('utf-8')
                record = self.decode_session(text)
            except (ValueError, TypeError, AttributeError, RecursionError) as error:
                self.unreadable_sessions[sid] = type(error).__name__
                continue
            yield sid, record, text

    @staticmethod
    def fresh(record, text=None):
        """A fresh deep copy of a record from :meth:`cached_sessions`: its committed JSON decoded again (a record the
        open batch holds: a JSON round trip, as :meth:`get` makes)."""
        return json.loads(text if text is not None else json.dumps(record, ensure_ascii=False))

    def cache_sessions(self, written):
        """Committed record writes enter the old path's inventory, while one is held, in commit order (INSERT OR
        REPLACE moves a row to the table's end, and so does this); under group sync (a ``record_filter``), a live
        session's write (``keep_record``) becomes its kept last write, line R2's comparison base. Inline, with no
        inventory held, a write decodes nothing here. Anything unexpected drops both rather than leave either unlike
        the table."""
        inventory, kept = self.inventory, self.session_cache
        keep = self.keep_record if self.record_filter is not None and kept is not None else None
        if inventory is None and keep is None:
            return
        try:
            for sid, text in written:
                record = None
                if inventory is not None:
                    record = json.loads(text)
                    inventory.pop(sid, None)
                    inventory[sid] = (record, text)
                if keep is not None:
                    if keep(sid):
                        kept[sid] = (record if record is not None else json.loads(text), text)
                    else:
                        kept.pop(sid, None)
        except Exception:
            self.forget_cached()

    def result_seen(self, sid, identity):
        return self.db.execute('SELECT 1 FROM results WHERE sid=? AND identity=?', (sid, identity)).fetchone() is not None

    def put_result(self, sid, identity, cursor, background, summary=None):
        """Record one native result once: its identity first, then (a second call) the summary of a background
        result, which no receipt holds; a user-origin result's summary lives on its input's receipt."""
        body = json.dumps(summary, ensure_ascii=False) if background and summary is not None else None
        self.db.execute('INSERT INTO results VALUES (?,?,?,?,?) ON CONFLICT(sid, identity) DO UPDATE SET '
                        'body=excluded.body WHERE excluded.body IS NOT NULL',
                        (sid, identity, int(cursor.rsplit(':', 1)[1]), 1 if background else 0, body))
        self.commit()

    def last_background_result(self, sid):
        """The newest background result's summary (a wake-up turn's last word), or None."""
        row = self.db.execute('SELECT body FROM results WHERE sid=? AND background=1 AND body IS NOT NULL '
                              'ORDER BY seq DESC LIMIT 1', (sid,)).fetchone()
        return json.loads(row[0]) if row else None

    def receipts(self, sid):
        return [self._receipt_read(row) for row in self.db.execute(
            'SELECT body, body_sha256 FROM receipts WHERE sid=?', (sid,))]

    def records(self, table, sid=None, where=None):
        """Every decoded body of one projection table (or of one sid). ``where`` is a fixed SQL condition written by
        the caller, never outside text: a background pass uses it so SQLite skips the rows it could never act on and
        only those it could are decoded on the host's one event loop."""
        if table not in ('recoveries', 'controls', 'quota_checks', 'observations', 'observer_recoveries'):
            raise ValueError('unsupported projection table')
        conditions, args = [], ()
        if sid is not None:
            conditions, args = ['sid=?'], (sid,)
        if where is not None:
            conditions.append(f'({where})')
        sql = f'SELECT body FROM {table}' + (' WHERE ' + ' AND '.join(conditions) if conditions else '')
        rows = [json.loads(row[0]) for row in self.db.execute(sql, args)]
        return rows

    def _decode_event_incident(self, sid, detail, cursor):
        """Hydrate original incident metadata for a v2 reference event without opening raw files."""
        if isinstance(detail, dict) and detail.get('storage_version') == 2 and isinstance(detail.get('incident_id'), str):
            row = self.db.execute('SELECT detail_json FROM escalations WHERE sid=? AND id=?',
                                  (sid, detail['incident_id'])).fetchone()
            if row is not None:
                return decode_incident(json.loads(row[0]), view='original', cursor=cursor)
        return {**detail, 'cursor': cursor} if isinstance(detail, dict) else detail

    def incident(self, sid, rid, *, include_request_raw=False):
        """Read the live singular incident shape from a retained attention escalation."""
        row = self.db.execute('SELECT detail_json, resolved_at FROM escalations WHERE sid=? AND id=?',
                              (sid, rid)).fetchone()
        if row is None:
            return None
        stored = json.loads(row[0])
        stored.setdefault('incident_id', rid)
        stored.setdefault('execution_id', 'cc-' + sid)
        stored.setdefault('native_uuid', sid)
        stored.setdefault('disposition', None)
        stored['resolved_at'] = row[1]
        raw = None
        if include_request_raw:
            detail = stored.get('detail') if isinstance(stored, dict) else None
            if isinstance(detail, dict) and isinstance(detail.get('request_ref'), dict):
                raw = self.request_raw(detail['request_ref'])
        return decode_incident(stored, view='current', request_raw=raw)

    def request_raw(self, ref):
        """Resolve a typed lexical request_ref from raw files and verify SHA-256 without float round-trip."""
        ref = _validate_request_ref(ref)
        cursor = ref['cursor']
        chunks, start = [], 0
        try:
            while True:
                page = self.raw(cursor=cursor, start=start, length=4 * 1024 * 1024)
                chunk = base64.b64decode(page['base64'], validate=True)
                chunks.append(chunk)
                start += len(chunk)
                if not page['has_more']:
                    break
                if not chunk:
                    raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                                {'cursor': cursor, 'reason': 'short_read'})
        except ValueError as err:
            if error_code(err) == RAW_UNAVAILABLE:
                raise
            reason = 'event_not_retained' if error_code(err) == EVENT_NOT_RETAINED else 'cursor_unavailable'
            raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                        {'cursor': cursor, 'reason': reason}) from err
        except OSError as err:
            reason = 'short_read' if err.errno == errno.ENODATA else 'io_error'
            raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                        {'cursor': cursor, 'reason': reason}) from err
        try:
            text, root = parse_record(b''.join(chunks))
            fragment = _walk_lexical_path(text, root, ref['path'])
        except (ValueError, KeyError, IndexError, UnicodeError, RecursionError) as err:
            raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                        {'cursor': cursor, 'reason': 'path_unavailable'}) from err
        if hashlib.sha256(fragment.encode('utf-8')).hexdigest() != ref['sha256']:
            raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                        {'cursor': cursor, 'reason': 'hash_mismatch'})
        return fragment

    def path(self, sid, generation, stream):
        if stream not in ('stdout', 'stderr', 'stdin'):
            raise ValueError('invalid raw stream')
        return self.root / sid / f'g{generation:06d}' / (stream + '.bin')

    def task_inputs_complete(self, sid, generation):
        return self.db.execute("SELECT 1 FROM task_inputs WHERE sid=? AND generation=? "
            "AND kind='coverage' AND lookup_key='' AND seq=0", (sid, generation)).fetchone() is not None

    def mark_task_inputs_complete(self, sid, generation):
        """Inside the caller's batch: a fresh generation, or a successfully indexed whole generation."""
        self.db.execute("INSERT OR IGNORE INTO task_inputs VALUES (?,?,'coverage','',0)", (sid, generation))

    # @beacon[
    #   id=opc@Store.index_task_frame,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Index every scoped assistant tool-use and exact task/run lifecycle frame by seq in the frame's batch using SQLite-bindable identity keys; retain repeated ids and leave raw input and uniqueness proof to full_task_input.,
    # ]
    def index_task_frame(self, sid, generation, seq, event, detail):
        """Only candidate pointers: no scope filtering, input cropping, or one-frame-per-id replacement.

        Legacy events may have no type metadata. Match the old scan's metadata predicates as well as the
        raw event type, including its lifecycle treatment of every system frame with null type metadata.
        Key encoding never makes an otherwise JSON-valid tool id inadmissible.
        """
        detail = detail if isinstance(detail, dict) else {}
        typ, keys = detail.get('type'), []
        if event.get('type') == 'assistant' and typ in (None, 'assistant'):
            message = event.get('message')
            blocks = message.get('content') if isinstance(message, dict) else None
            if isinstance(blocks, list):
                keys.extend(('tool', _task_tool_key(block['id'])) for block in blocks if isinstance(block, dict)
                    and block.get('type') == 'tool_use' and isinstance(block.get('id'), str) and block['id'])
        if (event.get('type') == 'system' and (typ is None or typ == 'system' and detail.get('subtype') in
                ('task_started', 'task_updated', 'task_progress', 'task_notification')) and
                isinstance(event.get('tool_use_id'), str) and event['tool_use_id']):
            keys.append(('task', _task_run_key(event.get('task_id'), event.get('run_id'))))
        self.db.executemany('INSERT OR IGNORE INTO task_inputs VALUES (?,?,?,?,?)',
                           [(sid, generation, kind, key, seq) for kind, key in keys])

    # @beacon[
    #   id=opc@Store.backfill_task_inputs,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Lazy one-generation task-input back-fill: SQLite's original assistant/lifecycle metadata predicates select every frame pointer and coverage in one batch with no yield; a nested savepoint isolates failure without committing a caller's otherwise-empty batch.,
    # ]
    def backfill_task_inputs(self, sid, generation):
        """No startup sweep. A partial generation is replaced and marked only after the scan succeeds.

        The savepoint matters when task_event asks from inside a native read's batch: an index failure
        must leave that read intact so full_task_input can still answer through its original scan.
        Start the outer SQLite transaction if the caller has only deferred records so far; releasing
        an outermost SAVEPOINT would otherwise commit before Store.batch's owner decides to commit.
        """
        with self.batch():
            if not self.db.in_transaction:
                self.db.execute('BEGIN')
            self.db.execute('SAVEPOINT task_inputs_backfill')
            try:
                self.db.execute('DELETE FROM task_inputs WHERE sid=? AND generation=?', (sid, generation))
                rows = self.db.execute("SELECT *, json_extract(detail,'$.type') AS input_type, "
                    "json_extract(detail,'$.subtype') AS input_subtype FROM events "
                    "WHERE sid=? AND generation=? AND kind='native_frame' "
                    "AND stream='stdout' AND (json_extract(detail,'$.type') IS NULL OR "
                    "json_extract(detail,'$.type')='assistant' OR (json_extract(detail,'$.type')='system' AND "
                    "json_extract(detail,'$.subtype') IN "
                    "('task_started','task_updated','task_progress','task_notification'))) ORDER BY seq",
                    (sid, generation))
                with ExitStack() as opened:
                    stream = None
                    for row in rows:
                        if stream is None:
                            stream = opened.enter_context(self.path(sid, generation, 'stdout').open('rb'))
                        stream.seek(row['offset'])
                        event = json.loads(stream.read(row['length']))
                        self.index_task_frame(sid, generation, row['seq'], event,
                                              {'type': row['input_type'], 'subtype': row['input_subtype']})
                self.mark_task_inputs_complete(sid, generation)
            except BaseException:
                self.db.execute('ROLLBACK TO task_inputs_backfill')
                self.db.execute('RELEASE task_inputs_backfill')
                raise
            self.db.execute('RELEASE task_inputs_backfill')

    # @beacon[
    #   id=opc@Store.task_input_rows,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Exact tool-id or task/run frame lookup after lazy per-generation coverage; return every matching seq in order for the unchanged raw-input proof, or None to use today's scan if the index cannot be read or back-filled.,
    # ]
    def task_input_rows(self, sid, generation, kind, lookup):
        """An empty answer is authoritative only with coverage; None requests the original scan."""
        try:
            key = _task_run_key(*lookup) if kind == 'task' else _task_tool_key(lookup)
            if not self.task_inputs_complete(sid, generation):
                self.backfill_task_inputs(sid, generation)
            return self.db.execute('SELECT e.* FROM task_inputs AS i JOIN events AS e ON e.seq=i.seq '
                'WHERE i.sid=? AND i.generation=? AND i.kind=? AND i.lookup_key=? ORDER BY i.seq',
                (sid, generation, kind, key)).fetchall()
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, RecursionError):
            return None  # index availability never changes a task answer into a new refusal or unknown

    # @beacon[
    #   id=opc@Store.append_bytes,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Append private generation stream bytes and return their offset through the one raw-append path (append_raw, which Neon's retained files share): fsync the file before indexing unless the group raw hook takes ownership, and sync its directory once. Raw bodies live here, not in display-row structure.,
    # ]
    def append_bytes(self, sid, generation, stream, data):
        return self.append_raw(self.path(sid, generation, stream), stream, data)

    # @beacon[
    #   id=opc@Store.append_raw,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=The one raw-append path for host-retained bytes, Claude's generation streams and Neon's retained files alike (hooks.bin, stdin.bin, pipe stdout.bin/stderr.bin; the transcript capture through agy_raw_append and a channel file another writer appends through sync_raw): append, answer the offset; the file's fsync is the group raw hook's (the next log round, before the log sync that covers the commit naming the bytes) or, inline, made here before any index names them; its directory synced once. Under group sync no retained-file fsync runs on the loop (part 1 R5).,
    # ]
    def append_raw(self, path, stream, data):
        path = Path(path)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'ab') as f:
            offset = f.tell()
            f.write(data)
            f.flush()
            self.sync_raw(path, stream, f.fileno())  # the bytes and the file size, before any index row names them
        if path not in self.synced:
            # The file's directory entry needs one sync after the file appears; from then on the file's own fsync
            # makes each append durable.
            sync_directory(path.parent)
            self.synced.add(path)
        return offset

    def sync_raw(self, path, stream, fd):
        """A retained raw file's sync, for bytes appended to ``path`` (open on ``fd``): the group raw hook takes it into
        the next log round, which syncs it before the log sync that covers any commit naming them; with no hook, or
        one that declines, it is fsynced here. Also for a file another writer appends (a Neon channel file the
        native process writes, read up to here)."""
        if self.raw_hook is None or not self.raw_hook(path, stream):
            os.fsync(fd)

    # @beacon[
    #   id=opc@Store.event,
    #   slice_labels=opc-basic,opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Retain v1 event metadata and raw coordinates with stream-end and task pointers in the caller's batch; no stream_ends_through watermark is written and the native host installs no inline row hook. Rolled-back or retired cursor allocations remain non-reusable.,
    # ]
    def event(self, sid, generation, kind, detail=None, stream=None, offset=None, length=None, arrival_time=None,
              _frame=None, _task_frame=None):
        # CF-04: outside a read, the append and its rows share one batch too. Nested batches remain no-ops.
        with self.batch():
            task_frame = kind == 'native_frame' and stream == 'stdout' and _task_frame is not None
            covered = task_frame and self.task_inputs_complete(sid, generation)
            values = (sid, generation, time.time() if arrival_time is None else arrival_time,
                      kind, json.dumps(detail or {}, ensure_ascii=False), stream, offset, length)
            seq = None
            if self.seq_floor:
                # A rolled-back batch handed out cursors up to seq_floor: skip past them, so a cursor once handed out
                # never names a different event.
                if self.event_head() < self.seq_floor:
                    seq = self.seq_floor + 1
                self.seq_floor = 0
            cursor = self.db.execute('INSERT INTO events(seq,sid,generation,time,kind,detail,stream,offset,length) '
                                     'VALUES (?,?,?,?,?,?,?,?,?)', (seq, *values))
            self.batch_high = max(self.batch_high, cursor.lastrowid)
            if sid and not self.rows_in_file():  # file mode: no row counter reads a touch (R1.10, line E)
                self.rows_changed.add(sid)
            if stream is not None and offset is not None and length is not None:
                self.db.execute('INSERT INTO stream_ends(sid,generation,stream,end) VALUES (?,?,?,?) '
                                'ON CONFLICT(sid,generation,stream) DO UPDATE SET end=MAX(stream_ends.end,excluded.end)',
                                (sid, generation, stream, offset + length))
            result = self.cursor(cursor.lastrowid)
            if task_frame:
                self.index_task_frame(sid, generation, cursor.lastrowid, _task_frame, detail)
                if covered:
                    self.mark_task_inputs_complete(sid, generation)
            if self.rows_writer is not None:
                self.rows_writer(sid, {result: _frame} if _frame is not None else None)
            return result

    def cursor(self, seq):
        return f'{self.identity}:{seq}'

    def parse_cursor(self, cursor):
        if cursor is None:
            return 0
        identity, seq = cursor.split(':', 1)
        if identity != self.identity or not seq.isdigit():
            raise ValueError('foreign or invalid durable cursor')
        seq = int(seq)
        last = self.event_head()
        if seq > last:
            raise ValueError('cursor ahead of durable log (gap)')
        return seq

    # @beacon[
    #   id=opc@Store.replay,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Read up to 500 event metadata records strictly after a store-identity cursor, optionally for one session; hydrates canonical v2 incident references metadata-only without raw reads, and emits schema-1 retention coverage plus local/global revisions and explicit gap signaling.,
    # ]
    def replay(self, cursor=None, sid=None, limit=100):
        seq = self.parse_cursor(cursor)
        limit = min(max(int(limit), 1), 500)
        sql = 'SELECT * FROM events WHERE seq>?'
        args = [seq]
        if sid:
            sql += ' AND sid=?'
            args.append(sid)
        rows = self.db.execute(sql + ' ORDER BY seq LIMIT ?', (*args, limit + 1)).fetchall()
        result = []
        for row in rows[:limit]:
            item = dict(row)
            cur = self.cursor(item.pop('seq'))
            detail = json.loads(item['detail'])
            if item['kind'] == 'incident':
                detail = self._decode_event_incident(item['sid'], detail, cur)
            item['detail'] = detail
            item['cursor'] = cur
            result.append(item)
        gap, retention = self._retention_info(seq, sid)
        return {'events': result, 'cursor': result[-1]['cursor'] if result else self.cursor(seq),
                'has_more': len(rows) > limit, 'gap': gap, 'retention': retention}

    # @beacon[
    #   id=opc@Store.raw,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Resolve one event cursor to an exact slice of its generation's raw file. Valid allocated cursors with no retained event raise coded event_not_retained; missing raw files raise coded ValueError raw_unavailable; short reads keep OSError(ENODATA); non-public I/O errors stay generic without path leaks.,
    # ]
    def raw(self, cursor, start=0, length=1024*1024):
        seq = self.parse_cursor(cursor)
        row = self.db.execute('SELECT * FROM events WHERE seq=?', (seq,)).fetchone()
        if not row:
            if seq > 0:
                raise coded(ValueError('event is no longer retained in working store'), EVENT_NOT_RETAINED,
                            {'cursor': cursor, 'retained': False})
            raise ValueError('event has no raw bytes')
        if not row['stream']:
            raise ValueError('event has no raw bytes')
        start, length = int(start), min(max(int(length), 1), 4*1024*1024)
        if start < 0 or start > row['length']:
            raise ValueError('raw slice outside event')
        try:
            with self.path(row['sid'], row['generation'], row['stream']).open('rb') as f:
                f.seek(row['offset'] + start)
                data = f.read(min(length, row['length'] - start))
        except FileNotFoundError as err:
            raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                        {'cursor': cursor, 'reason': 'missing_file'}) from err
        if len(data) != min(length, row['length'] - start):
            # Line R2 (clarification 105): a file shorter than its event (a machine crash under group sync can leave
            # one) is a short read; ENODATA tells it apart, and it stays today's OSError.
            raise OSError(errno.ENODATA, 'durable raw record missing bytes (short-read)')
        return {'base64': base64.b64encode(data).decode('ascii'), 'start': start,
                'next_start': start + len(data), 'total': row['length'],
                'has_more': start + len(data) < row['length']}

    # @beacon[
    #   id=opc@Store.raw_frames,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read-only whole-frame batch over allocation high-water (event_head): one open per stream, at most 4 MiB and 1000 cursors per call, reporting explicit skip reasons including event-not-retained, raw-unavailable and short-read without substituting bytes.,
    # ]
    def raw_frames(self, cursors, budget=4*1024*1024):
        """Read one bounded slice of requested frames, never a limit on the caller's history."""
        if not isinstance(cursors, list):
            raise ValueError('cursors must be a list')
        budget = min(max(int(budget), 1), 4*1024*1024)
        last = self.event_head()
        frames, skipped, remaining, streams, used = {}, [], cursors[1000:], {}, 0
        with ExitStack() as opened:
            for number, cursor in enumerate(cursors[:1000]):
                try:
                    identity, seq = cursor.split(':', 1)
                    if not seq.isdigit():
                        raise ValueError('invalid sequence')
                    seq = int(seq)
                except (AttributeError, ValueError):
                    skipped.append({'cursor': cursor, 'reason': 'invalid-cursor'})
                    continue
                if identity != self.identity:
                    skipped.append({'cursor': cursor, 'reason': 'foreign-cursor'})
                    continue
                if seq > last:
                    skipped.append({'cursor': cursor, 'reason': 'invalid-cursor'})
                    continue
                row = self.db.execute('SELECT sid,generation,stream,offset,length FROM events WHERE seq=?',
                                      (seq,)).fetchone()
                if not row:
                    skipped.append({'cursor': cursor, 'reason': 'event-not-retained' if seq > 0 else 'no-raw'})
                    continue
                if not row['stream']:
                    skipped.append({'cursor': cursor, 'reason': 'no-raw'})
                    continue
                total = row['length']
                if total > budget:
                    skipped.append({'cursor': cursor, 'reason': 'oversize'})
                    continue
                if used + total > budget:
                    remaining = cursors[number:]
                    break
                path = self.path(row['sid'], row['generation'], row['stream'])
                if path not in streams:
                    try:
                        streams[path] = opened.enter_context(path.open('rb'))
                    except OSError:
                        streams[path] = None
                stream = streams[path]
                if stream is None:
                    skipped.append({'cursor': cursor, 'reason': 'raw-unavailable'})
                    continue
                stream.seek(row['offset'])
                data = stream.read(total)
                used += len(data)  # short reads consume this call's I/O budget too
                if len(data) != total:
                    skipped.append({'cursor': cursor, 'reason': 'short-read'})
                    continue
                frames[cursor] = {'base64': base64.b64encode(data).decode('ascii'), 'total': total}
        return {'frames': frames, 'remaining': remaining, 'skipped': skipped}

    # @beacon[
    #   id=opc@Store.retire_stream_batch,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Retain bounded proved closed-stream delta retirement, thinking coalescing, raw classification and local/global revision rules without a dead row_sets presence query; stream ends, task coverage and other in-progress streams remain untouched.,
    # ]
    def retire_stream_batch(self, candidate, *, after=None, limit=250, stop=None, defer_sync=True):
        """Retire finalized content deltas and coalesce thinking_tokens runs in one bounded Store.batch."""
        from .rows import BLOCK_INDEX_LIMIT, stream_header
        started = time.monotonic()
        if not isinstance(candidate, dict) or candidate.get('schema') != 1:
            raise ValueError('invalid retirement candidate')
        if candidate.get('store') != self.identity or str(candidate.get('store_epoch', '0')) != self._store_epoch():
            return {'status': 'skipped', 'next': after, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': self.source_revision(candidate.get('sid')), 'reason': 'store_mismatch',
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}
        sid = candidate['sid']
        target_gen = int(candidate['generation'])
        target_scope = str(candidate['scope'])
        origin = str(candidate['origin'])
        origin_seq = self.parse_cursor(origin)
        final_through = int(candidate['final_through'])
        closed_through = candidate.get('closed_through')
        if closed_through is not None:
            closed_through = int(closed_through)
        scan_bound = int(candidate['scan_bound'])
        if self.depth:
            raise RuntimeError('retire_stream_batch requires its own Store.batch')
        if (origin_seq <= 0 or origin_seq > scan_bound or final_through > scan_bound
                or (closed_through is not None and closed_through < final_through)):
            return {'status': 'skipped', 'next': after, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': self.source_revision(sid), 'reason': 'invalid_bounds',
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}
        if self._tombstone_working_store(sid) is not None:
            return {'status': 'skipped', 'next': None, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': self.source_revision(sid), 'reason': 'archived',
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}

        limit = min(max(int(limit), 1), 250)
        ws = self._working_store_row(sid)
        prog = ws.get('in_progress')
        if isinstance(prog, dict) and prog.get('origin') and prog.get('origin') != origin:
            return {'status': 'deferred', 'next': after, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': int(ws.get('revision', 0)), 'reason': 'other_stream_in_progress',
                    'in_progress_origin': prog.get('origin'),
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}
        if not (isinstance(prog, dict) and prog.get('origin') == origin) and _stream_retired(ws, origin_seq):
            return {'status': 'complete', 'next': None, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': int(ws.get('revision', 0)), 'reason': 'already_retired',
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}
        if isinstance(prog, dict) and prog.get('origin') == origin:
            last_seq = int(after) if after is not None else int(prog.get('last_seq', origin_seq - 1))
            discovered_end = prog.get('discovered_end')
            if discovered_end is None and closed_through is not None:
                discovered_end = closed_through
            last_thinking_seq = prog.get('last_thinking_seq')
            input_delta_blocks = set(prog.get('input_delta_blocks') or ())
        else:
            last_seq = int(after) if after is not None else (origin_seq - 1)
            discovered_end = closed_through
            last_thinking_seq = None
            input_delta_blocks = set()

        effective_end = discovered_end if discovered_end is not None else scan_bound
        if last_seq >= effective_end:
            retired_changed = _mark_stream_retired(ws, origin_seq)
            if (isinstance(prog, dict) and prog.get('origin') == origin) or retired_changed:
                with self.batch(defer_sync=defer_sync):
                    ws = self._working_store_row(sid)
                    if isinstance(ws.get('in_progress'), dict) and ws['in_progress'].get('origin') == origin:
                        ws['in_progress'] = None
                    _mark_stream_retired(ws, origin_seq)
                    ws.setdefault('limitations', {}).pop(origin, None)
                    self.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                    (sid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))
            return {'status': 'complete', 'next': None, 'events_removed': 0,
                    'deltas_removed': 0, 'thinking_coalesced': 0, 'stops_marked': 0,
                    'revision': int(ws.get('revision', 0)), 'reason': 'already_complete',
                    'elapsed_ms': round((time.monotonic() - started) * 1000, 3)}

        rows = self.db.execute(
            'SELECT seq, generation, kind, detail, stream, offset, length FROM events '
            'WHERE sid=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?',
            (sid, last_seq, effective_end, limit)).fetchall()

        to_delete = []
        stops_to_mark = []
        deltas_removed = 0
        thinking_coalesced = 0
        examined_seq = last_seq
        status = 'in_progress'
        reason = None
        unavailable_info = None
        hit_next_start = False
        stopped_early = False

        with ExitStack() as opened:
            raw_streams = {}

            def read_untagged_header(ev_row):
                key = (ev_row['generation'], ev_row['stream'])
                stream_file = raw_streams.get(key)
                if key not in raw_streams:
                    try:
                        stream_file = opened.enter_context(self.path(sid, ev_row['generation'], ev_row['stream']).open('rb'))
                    except OSError as err:
                        raw_streams[key] = None
                        return None, f'raw_unavailable:{type(err).__name__}'
                    raw_streams[key] = stream_file
                if stream_file is None:
                    return None, 'raw_unavailable'
                try:
                    stream_file.seek(ev_row['offset'])
                    data = stream_file.read(ev_row['length'])
                except OSError as err:
                    return None, f'raw_read_error:{type(err).__name__}'
                if len(data) != ev_row['length']:
                    return None, 'short_read'
                try:
                    text, root = parse_record(data)
                    return stream_header(text, root), None
                except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as err:
                    return None, f'unclassifiable:{type(err).__name__}'

            for idx_row, ev_row in enumerate(rows):
                if idx_row > 0 and stop is not None and stop(ev_row):
                    stopped_early = True
                    break
                seq = ev_row['seq']
                if discovered_end is not None and seq > discovered_end:
                    status = 'complete'
                    break
                try:
                    detail = json.loads(ev_row['detail']) if ev_row['detail'] else {}
                except ValueError:
                    detail = {}
                kind = ev_row['kind']
                if kind == 'native_frame' and ev_row['stream'] == 'stdout':
                    typ = detail.get('type')
                    sub = detail.get('subtype')
                    if typ == 'stream_event':
                        if ev_row['generation'] != target_gen:
                            last_thinking_seq = None
                            examined_seq = seq
                            continue
                        si = detail.get('source_index')
                        if isinstance(si, dict) and si.get('schema') == 1:
                            ev_scope = si.get('scope')
                            stream_type = si.get('stream_type')
                            block = si.get('block')
                            delta_type = si.get('delta_type')
                        else:
                            hdr, err_reason = read_untagged_header(ev_row)
                            if hdr is None:
                                status = 'unavailable'
                                reason = err_reason
                                unavailable_info = {'origin': origin, 'seq': seq, 'reason': err_reason}
                                break
                            ev_scope = hdr.get('scope')
                            stream_type = hdr.get('stream_type')
                            block = hdr.get('block')
                            delta_type = hdr.get('delta_type')
                        if ev_scope is None or stream_type is None:
                            status = 'unavailable'
                            reason = 'unclassifiable:stream_event'
                            unavailable_info = {'origin': origin, 'seq': seq, 'reason': reason}
                            break
                        if ev_scope != target_scope:
                            last_thinking_seq = None
                            examined_seq = seq
                            continue
                        if stream_type == 'message_start':
                            if seq > origin_seq:
                                hit_next_start = True
                                last_thinking_seq = None
                                if discovered_end is None:
                                    status = 'unavailable'
                                    reason = 'stop_not_found_before_next_message'
                                    unavailable_info = {'origin': origin, 'seq': seq, 'reason': reason}
                                else:
                                    status = 'complete'
                                break
                            last_thinking_seq = None
                        elif stream_type == 'content_block_delta':
                            if discovered_end is None and seq > final_through:
                                # No finalized block delta can legitimately occur after final_through without a stop.
                                status = 'unavailable'
                                reason = 'unexpected_delta_after_final'
                                unavailable_info = {'origin': origin, 'seq': seq, 'reason': reason}
                                break
                            if (delta_type in ('text_delta', 'thinking_delta', 'signature_delta', 'input_json_delta')
                                    and type(block) is int and 0 <= block < BLOCK_INDEX_LIMIT):
                                to_delete.append(seq)
                                deltas_removed += 1
                                if delta_type == 'input_json_delta':
                                    input_delta_blocks.add(block)
                            else:
                                last_thinking_seq = None
                        elif stream_type == 'content_block_stop':
                            last_thinking_seq = None
                            if type(block) is int and block in input_delta_blocks:
                                if not (isinstance(detail.get('working_store'), dict)
                                        and detail['working_store'].get('deltas_collected') is True):
                                    new_detail = dict(detail)
                                    new_detail['working_store'] = {'schema': 1, 'deltas_collected': True}
                                    stops_to_mark.append((seq, new_detail))
                                input_delta_blocks.discard(block)
                        elif stream_type == 'message_stop':
                            last_thinking_seq = None
                            if discovered_end is None:
                                discovered_end = max(seq, final_through)
                                effective_end = discovered_end
                        else:
                            last_thinking_seq = None
                    elif typ == 'system' and sub == 'thinking_tokens':
                        si = detail.get('source_index')
                        if isinstance(si, dict) and si.get('schema') == 1:
                            ev_scope = si.get('scope')
                        else:
                            parent = detail.get('parent_tool_use_id')
                            ev_scope = ('agent:' + parent if parent else 'main') if (
                                parent is None or isinstance(parent, str)) else None
                        if ev_row['generation'] == target_gen and ev_scope == target_scope:
                            if discovered_end is None and seq > final_through:
                                last_thinking_seq = None
                            else:
                                if last_thinking_seq is not None:
                                    to_delete.append(last_thinking_seq)
                                    thinking_coalesced += 1
                                last_thinking_seq = seq
                        else:
                            last_thinking_seq = None
                    else:
                        last_thinking_seq = None
                else:
                    last_thinking_seq = None
                examined_seq = seq
                if discovered_end is not None and examined_seq >= discovered_end:
                    status = 'complete'
                    break

        if status == 'in_progress' and not hit_next_start and not stopped_early:
            if len(rows) < limit or examined_seq >= effective_end:
                if discovered_end is None:
                    status = 'unavailable'
                    reason = 'stop_not_found'
                    unavailable_info = {'origin': origin, 'seq': examined_seq, 'reason': reason}
                else:
                    status = 'complete'

        mutated = bool(to_delete or stops_to_mark)
        # Never commit partial deletions or stop markers from a slice that hit an unavailable/unverified boundary.
        if status == 'unavailable':
            to_delete.clear()
            stops_to_mark.clear()
            deltas_removed = 0
            thinking_coalesced = 0
            mutated = False

        with self.batch(defer_sync=defer_sync):
            if to_delete:
                self.db.executemany('DELETE FROM events WHERE seq=?', [(s,) for s in to_delete])
            if stops_to_mark:
                self.db.executemany('UPDATE events SET detail=? WHERE seq=?',
                                    [(json.dumps(d, ensure_ascii=False), s) for s, d in stops_to_mark])
            ws = self._working_store_row(sid)
            if mutated:
                max_affected = max([*to_delete, *(s for s, _ in stops_to_mark)])
                ws['revision'] = int(ws.get('revision', 0)) + 1
                ws['retired_through'] = max(int(ws.get('retired_through', 0) or 0), max_affected)
                ws['reason'] = 'finalized_stream_compaction'
                ws['complete'] = {'rows': True, 'activity': True, 'inputs': True,
                                  'incidents': True, 'raw_events': False}
                c = ws.setdefault('counters', _default_working_store()['counters'])
                c['events_removed'] = int(c.get('events_removed', 0)) + len(to_delete)
                c['deltas_removed'] = int(c.get('deltas_removed', 0)) + deltas_removed
                c['thinking_coalesced'] = int(c.get('thinking_coalesced', 0)) + thinking_coalesced
                c['stops_marked'] = int(c.get('stops_marked', 0)) + len(stops_to_mark)
                g = self._global_working_store()
                g['revision'] = int(g.get('revision', 0)) + 1
                g['compacted_through'] = max(int(g.get('compacted_through', 0) or 0), max_affected)
                gc_ = g.setdefault('counters', _default_global_working_store()['counters'])
                gc_['events_removed'] = int(gc_.get('events_removed', 0)) + len(to_delete)
                gc_['deltas_removed'] = int(gc_.get('deltas_removed', 0)) + deltas_removed
                gc_['thinking_coalesced'] = int(gc_.get('thinking_coalesced', 0)) + thinking_coalesced
                gc_['stops_marked'] = int(gc_.get('stops_marked', 0)) + len(stops_to_mark)
                self._save_global_working_store(g)
            retired_changed = False
            if status == 'complete':
                ws['in_progress'] = None
                ws.setdefault('limitations', {}).pop(origin, None)
                retired_changed = _mark_stream_retired(ws, origin_seq)
            elif status == 'unavailable':
                ws['in_progress'] = None
                lim_info = dict(unavailable_info or {'origin': origin, 'reason': reason})
                lim_info['row_epoch'] = str(candidate.get('row_epoch') or '')
                lim_info['scan_bound'] = scan_bound
                if input_delta_blocks:
                    lim_info['pending_input_delta_blocks'] = sorted(input_delta_blocks)
                ws.setdefault('limitations', {})[origin] = lim_info
            else:
                ws['in_progress'] = {
                    'origin': origin,
                    'last_seq': examined_seq,
                    'discovered_end': discovered_end,
                    'last_thinking_seq': last_thinking_seq,
                    'input_delta_blocks': sorted(input_delta_blocks),
                }
            if mutated or status != 'complete' or prog is not None or retired_changed:
                self.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                (sid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))

        return {
            'status': status,
            'next': examined_seq if status == 'in_progress' else None,
            'events_removed': len(to_delete),
            'deltas_removed': deltas_removed,
            'thinking_coalesced': thinking_coalesced,
            'stops_marked': len(stops_to_mark),
            'revision': int(ws.get('revision', 0)),
            'reason': reason,
            'elapsed_ms': round((time.monotonic() - started) * 1000, 3),
        }

    # @beacon[
    #   id=opc@Store.working_store_status,
    #   slice_labels=opc-host-store,opc-rows,
    #   kind=ast,
    #   comment=Read working-store revisions, committed counters, active progress, limitations and physical compaction facts without Catalog readiness; legacy row-set backlog is now zero because its table is dropped, never queried.,
    # ]
    def working_store_status(self, sid=None):
        """Plain read-only summary dict of local/global revision, committed counters, backlog summary and limitations."""
        auto_vacuum = self.db.execute('PRAGMA auto_vacuum').fetchone()[0]
        page_count = self.db.execute('PRAGMA page_count').fetchone()[0]
        freelist_count = self.db.execute('PRAGMA freelist_count').fetchone()[0]
        page_size = self.db.execute('PRAGMA page_size').fetchone()[0]
        db_path = self.root / 'host.sqlite3'
        wal_path = self.root / 'host.sqlite3-wal'
        try:
            main_bytes = db_path.stat().st_size
        except OSError:
            main_bytes = None
        try:
            wal_bytes = wal_path.stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        except OSError:
            wal_bytes = None
        cg_row = self.db.execute("SELECT value FROM meta WHERE key='working_store_compaction_generation'").fetchone()
        compaction_gen = int(cg_row[0]) if cg_row and str(cg_row[0]).isdigit() else 0
        storage = {
            'auto_vacuum': auto_vacuum,
            'initial_compaction_pending': auto_vacuum != 2,
            'page_count': page_count,
            'freelist_count': freelist_count,
            'page_size': page_size,
            'main_bytes': main_bytes,
            'wal_bytes': wal_bytes,
            'checkpoint_pending': bool(wal_bytes and wal_bytes > 0),
            'compaction_generation': compaction_gen,
            'event_head': self.event_head(),
        }
        if sid is not None:
            ws = self._working_store_row(sid)
            tomb = self._tombstone_working_store(sid)
            legacy_present = False
            return {
                'schema': 1,
                'sid': sid,
                'revision': self.source_revision(sid),
                'retired_through': int((tomb or ws).get('through', ws.get('retired_through', 0)) or 0),
                'reason': (tomb or ws).get('reason'),
                'counters': dict(ws.get('counters') or _default_working_store()['counters']),
                'backlog': {'in_progress': ws.get('in_progress'), 'legacy_present': legacy_present},
                'limitations': dict(ws.get('limitations') or {}),
                'storage': storage,
            }
        g = self._global_working_store()
        active_in_progress = 0
        limitations = dict(g.get('limitations') or {})
        try:
            for row_sid, body in self.db.execute('SELECT sid, body FROM working_store'):
                try:
                    item = json.loads(body)
                except ValueError:
                    continue
                if item.get('in_progress'):
                    active_in_progress += 1
                if item.get('limitations'):
                    limitations[row_sid] = item['limitations']
        except sqlite3.OperationalError:
            pass
        legacy_sets = 0
        return {
            'schema': 1,
            'revision': int(g.get('revision', 0)),
            'compacted_through': int(g.get('compacted_through', 0) or 0),
            'forgotten_through': int(g.get('forgotten_through', 0) or 0),
            'counters': dict(g.get('counters') or _default_global_working_store()['counters']),
            'backlog': {'in_progress_sessions': active_in_progress, 'legacy_sets': legacy_sets},
            'limitations': limitations,
            'storage': storage,
        }

    def inventory_duplicates_state(self):
        """N2 piece 1's persisted walk (``meta.inventory_duplicates``), or None before its first range."""
        row = self.db.execute("SELECT value FROM meta WHERE key='inventory_duplicates'").fetchone()
        try:
            state = json.loads(row[0]) if row else None
        except ValueError:
            return None
        return state if isinstance(state, dict) else None

    # @beacon[
    #   id=opc@Store.drop_inventory_duplicates,
    #   slice_labels=opc-rows,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=One 250-row downward step deduplicating legacy observation_inventoried rows below the store's recorded restart floor: keeps the newest row per observation_id in a persisted side table, deletes older duplicates, advances per-session working_store retirement metadata and global compacted_through so by-seq reads answer event_not_retained, and drops the side table when complete.,
    # ]
    def drop_inventory_duplicates(self, floor, *, limit=INVENTORY_DUPLICATES_RANGE, skip=None, defer_sync=True):
        """One downward range of the duplicate walk (P4 rev 2.7 §12 piece 1). ``floor``: the first sequence the
        01:13Z host wrote; rows at or above it are never read. ``skip(sid)`` True leaves a row alone (a session whose
        forget is under way: the forget deletes it). A row whose ``observation_id`` cannot be read is kept. Answers
        ``{status: 'running' | 'done', examined, removed, kept, cursor}``."""
        if self.depth or self.db.in_transaction:
            raise RuntimeError('drop_inventory_duplicates requires no open transaction or Store.batch')
        if type(floor) is not int or floor <= 0:
            raise ValueError('the duplicate walk needs a positive sequence floor')
        state = self.inventory_duplicates_state() or {
            'floor': floor, 'cursor': floor, 'done': False, 'examined': 0, 'removed': 0, 'kept': 0, 'sessions': 0}
        if state.get('floor') != floor:
            raise ValueError('the duplicate walk was started at another floor')
        if state.get('done'):
            return {'status': 'done', 'examined': 0, 'removed': 0, 'kept': 0, 'cursor': state.get('cursor')}
        rows = self.db.execute(
            "SELECT seq, sid, CASE WHEN kind='observation_inventoried' THEN detail END FROM events "
            'WHERE seq < ? ORDER BY seq DESC LIMIT ?', (int(state['cursor']), int(limit))).fetchall()
        doomed, kept = {}, 0
        with self.batch(defer_sync=defer_sync):
            self.db.execute(f'CREATE TABLE IF NOT EXISTS {INVENTORY_DUPLICATES_SEEN}(observation_id TEXT PRIMARY KEY)')
            for seq, sid, detail in rows:
                if detail is None or (skip is not None and skip(sid)):
                    continue
                try:
                    observation = json.loads(detail).get('observation_id')
                except (ValueError, AttributeError, TypeError):
                    observation = None
                if not isinstance(observation, str) or not observation:
                    continue
                if self.db.execute(f'SELECT 1 FROM {INVENTORY_DUPLICATES_SEEN} WHERE observation_id=?',
                                   (observation,)).fetchone():
                    doomed.setdefault(sid, []).append(seq)
                else:
                    self.db.execute(f'INSERT INTO {INVENTORY_DUPLICATES_SEEN} VALUES (?)', (observation,))
                    kept += 1
            removed = 0
            if doomed:
                g = self._global_working_store()
                for sid, seqs in doomed.items():
                    self.db.executemany('DELETE FROM events WHERE seq=?', [(seq,) for seq in seqs])
                    removed += len(seqs)
                    if self._rows_counters is not None:
                        previous = self._rows_counters.states.get(sid)
                        if previous is not None:
                            self.rows_deleted[sid] = self.rows_deleted.get(sid, 0) + sum(s > previous[1] for s in seqs)
                    if sid and not self.rows_in_file():
                        self.rows_changed.add(sid)
                    ws = self._working_store_row(sid)
                    ws['revision'] = int(ws.get('revision', 0)) + 1
                    ws['retired_through'] = max(int(ws.get('retired_through', 0) or 0), max(seqs))
                    ws['reason'] = ws.get('reason') or 'finalized_stream_compaction'
                    ws['complete'] = {**{'rows': True, 'activity': True, 'inputs': True, 'incidents': True},
                                      **(ws.get('complete') or {}), 'raw_events': False}
                    kinds = ws.setdefault('retired_kinds', [])
                    if 'observation_inventoried' not in kinds:
                        kinds.append('observation_inventoried')
                    c = ws.setdefault('counters', _default_working_store()['counters'])
                    c['events_removed'] = int(c.get('events_removed', 0)) + len(seqs)
                    self.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                    (sid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))
                g['revision'] = int(g.get('revision', 0)) + 1
                g['compacted_through'] = max(int(g.get('compacted_through', 0) or 0),
                                             max(max(seqs) for seqs in doomed.values()))
                gc_ = g.setdefault('counters', _default_global_working_store()['counters'])
                gc_['events_removed'] = int(gc_.get('events_removed', 0)) + removed
                self._save_global_working_store(g)
            state.update(cursor=rows[-1][0] if rows else 0, examined=int(state['examined']) + len(rows),
                         removed=int(state['removed']) + removed, kept=int(state['kept']) + kept,
                         sessions=int(state.get('sessions', 0)) + len(doomed))
            if len(rows) < limit:
                state['done'] = True
                self.db.execute(f'DROP TABLE IF EXISTS {INVENTORY_DUPLICATES_SEEN}')
            self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                            ('inventory_duplicates', json.dumps(state, separators=(',', ':'))))
        return {'status': 'done' if state['done'] else 'running', 'examined': len(rows), 'removed': removed,
                'kept': kept, 'cursor': state['cursor']}

    def observation_owners_after(self, after, limit=16):
        """N2 piece 2's one pass: the next ``limit`` distinct owner sessions of the ``sid=''`` observations after
        ``after``, in owner order, read through ``observations_by_owner`` (never the table)."""
        if not self.observations_indexed:
            return []
        return [row[0] for row in self.db.execute(
            f"SELECT DISTINCT {OBSERVATION_OWNER} AS owner FROM observations INDEXED BY observations_by_owner "
            f"WHERE sid='' AND {OBSERVATION_OWNER} > ? ORDER BY owner LIMIT ?", (after or '', int(limit)))]

    # @beacon[
    #   id=opc@Store.expire_finished_recovery,
    #   slice_labels=opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Examine one observer_recoveries row after a rowid cursor, preserving the agenda completion predicate; delete only finished reports seven days past their last write and return the next cursor.,
    # ]
    def expire_finished_recovery(self, after, now, *, keep=RECOVERY_KEEP_SECONDS):
        """One row of N2 piece 3 (P4 rev 2.7 §12). ``after`` is a rowid cursor; ``now`` wall-clock seconds. A row is
        finished when the agenda derives no entry from it (``agenda.derive``: the rule the agenda keeps open rows by),
        and goes once its last write is ``keep`` seconds old. Answers ``(next_after or None, deleted)``."""
        from .agenda import derive
        if self.depth or self.db.in_transaction:
            raise RuntimeError('expire_finished_recovery requires no open transaction or Store.batch')
        row = self.db.execute(
            "SELECT rowid, rid, json_extract(body,'$.updated_at') FROM observer_recoveries "
            "WHERE sid='' AND rowid > ? ORDER BY rowid LIMIT 1", (int(after or 0),)).fetchone()
        if row is None:
            return None, False
        rowid, rid, updated = row
        if type(updated) not in (int, float) or now - updated < keep:
            return rowid, False
        facts = self.db.execute(
            "SELECT json_extract(body,'$.publication_enabled'), json_type(body,'$.publication'), "
            "json_extract(body,'$.publication.status'), json_extract(body,'$.publication.last_attempt_at'), "
            "json_extract(body,'$.conductor_notices'), json_type(body,'$.transition'), "
            "json_type(body,'$.transition.service'), json_extract(body,'$.transition.service.state'), "
            "json_extract(body,'$.transition.host_stop_intended'), "
            "json_extract(body,'$.transition.requested_transition') FROM observer_recoveries WHERE rowid=?",
            (rowid,)).fetchone()
        enabled, publication_type, status, last, notices, transition_type, service_type, service_state, \
            stop_intended, requested = facts
        body = {'publication_enabled': (False if enabled == 0 else enabled)}
        if publication_type == 'object':
            body['publication'] = {'status': status, 'last_attempt_at': last}
        try:
            body['conductor_notices'] = json.loads(notices) if notices else None
        except ValueError:
            return rowid, False
        if transition_type is not None and transition_type != 'null':
            # Any shape the agenda's rule would not read as released is kept as a non-dict, so the row stays.
            transition = {'host_stop_intended': bool(stop_intended), 'requested_transition': requested}
            if service_type is not None:
                transition['service'] = {'state': service_state} if service_type == 'object' else service_type
            body['transition'] = transition if transition_type == 'object' else transition_type
        if derive('observer_recoveries', body):
            return rowid, False
        with self.batch(defer_sync=True):
            self.db.execute("DELETE FROM observer_recoveries WHERE rowid=? AND sid='' AND rid=?", (rowid, rid))
        return rowid, True

    # @beacon[
    #   id=opc@Store.expire_control_step,
    #   slice_labels=opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=One rowid step per surviving control table: expire Claude receipts and Neon Sends 30 days after closure, resolved escalations after 30 days, quota checks after 90 days and native hook pointers after 30 days; retire terminal controls in one deferred batch without an unbounded scan.,
    # ]
    def expire_control_step(self, now):
        """Bounded rolling maintenance, independent of event-history retention and page reclamation."""
        doomed = []
        for table in ('receipts', 'escalations', 'quota_checks', 'agy_events', 'controls', 'agy_sends'):
            after = self.control_ttl_after.get(table, 0)
            if table == 'receipts':
                columns = 'rowid,sid,created_at'
            elif table == 'escalations':
                columns = 'rowid,status,resolved_at'
            elif table == 'agy_events':
                columns = 'rowid,time'
            elif table == 'agy_sends':
                columns = 'rowid,host_uuid,accepted_at'
            else:
                columns = 'rowid,sid,body'
            row = self.db.execute(f'SELECT {columns} FROM {table} WHERE rowid>? ORDER BY rowid LIMIT 1',
                                  (after,)).fetchone()
            if row is None:
                self.control_ttl_after[table] = 0
                continue
            self.control_ttl_after[table] = row[0]
            expired = False
            if table in ('receipts', 'agy_sends'):
                session = (self.agy_get('execution', row[1]) if table == 'agy_sends'
                           else self.get('sessions', row[1])) or {}
                stamps = ((session.get('close') or {}).get('closed_at'), session.get('exited_at'), session.get('ended_at'))
                closed = max((stamp for stamp in stamps if type(stamp) in (int, float)), default=None)
                ended = session.get('owner') == 'gone' or session.get('state') in ('closed', 'ended', 'exited')
                expired = ended and type(closed) in (int, float) and now - closed >= 30 * 86400
            elif table == 'escalations':
                expired = row[1] == 'resolved' and row[2] is not None and now - row[2] >= 30 * 86400
            elif table == 'agy_events':
                expired = now - row[1] >= 30 * 86400
            else:
                body = json.loads(row[2])
                if table == 'quota_checks':
                    at = body.get('detected_at') or body.get('created_at') or body.get('time')
                    expired = type(at) in (int, float) and now - at >= 90 * 86400
                else:
                    session = self.get('sessions', row[1]) or {}
                    closed = session.get('owner') == 'gone' or session.get('state') in ('closed', 'ended', 'exited')
                    previous = body.get('generation') != session.get('generation')
                    terminal = body.get('response') is not None or body.get('responded') or body.get('status') in (
                        'success', 'error', 'replied', 'applied', 'no_op_applied', 'superseded',
                        'refused', 'unsupported', 'cancelled', 'withheld', 'uncertain', 'mismatch')
                    expired = (closed or previous) and bool(terminal)
            if expired:
                doomed.append((table, row[0]))
        if doomed:
            with self.batch(defer_sync=True):
                for table, rowid in doomed:
                    if table == 'agy_sends':
                        self.db.execute('UPDATE agy_versions SET records_version=records_version+1 '
                                        'WHERE host_uuid=(SELECT host_uuid FROM agy_sends WHERE rowid=?)', (rowid,))
                    self.db.execute(f'DELETE FROM {table} WHERE rowid=?', (rowid,))
        return {table: 1 for table, _ in doomed}

    # @beacon[
    #   id=opc@Store.reclaim_pages,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Run bounded PRAGMA incremental_vacuum(pages) on host.sqlite3 outside any open transaction as an ordinary tracked commit (deferred under group sync via Syncer checkpoint ownership); reclaims freelist pages on the shared file when auto_vacuum=INCREMENTAL is active and reports logical freed pages, checkpoint_pending, and main/WAL bytes separately.,
    # ]
    def reclaim_pages(self, pages=64, *, defer_sync=True):
        """Bounded PRAGMA incremental_vacuum(pages) as an ordinary tracked commit (deferred under group sync); reports logical/WAL/main bytes separately."""
        if self.depth or self.db.in_transaction:
            raise RuntimeError('reclaim_pages requires no open transaction or Store.batch')
        pages = max(1, int(pages))
        auto_vacuum = self.db.execute('PRAGMA auto_vacuum').fetchone()[0]
        page_size = self.db.execute('PRAGMA page_size').fetchone()[0]
        page_count_before = self.db.execute('PRAGMA page_count').fetchone()[0]
        freelist_before = self.db.execute('PRAGMA freelist_count').fetchone()[0]
        reclaimed = 0
        if auto_vacuum == 2 and freelist_before > 0:
            self.db.execute(f'PRAGMA incremental_vacuum({pages})').fetchall()
            self.commit_seq += 1
            if self.sync_hook is not None:
                self.sync_hook(defer_sync or self.defer > 0)
        page_count_after = self.db.execute('PRAGMA page_count').fetchone()[0]
        freelist_after = self.db.execute('PRAGMA freelist_count').fetchone()[0]
        reclaimed = max(0, page_count_before - page_count_after)
        db_path = self.root / 'host.sqlite3'
        wal_path = self.root / 'host.sqlite3-wal'
        try:
            main_bytes = db_path.stat().st_size
        except OSError:
            main_bytes = None
        try:
            wal_bytes = wal_path.stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        except OSError:
            wal_bytes = None
        checkpoint_pending = bool((wal_bytes is not None and wal_bytes > 0)
                                  or (main_bytes is not None and main_bytes > page_count_after * page_size))
        return {
            'auto_vacuum': auto_vacuum,
            'initial_compaction_pending': auto_vacuum != 2,
            'requested_pages': pages,
            'reclaimed_pages': reclaimed,
            'freelist_before': freelist_before,
            'freelist_after': freelist_after,
            'page_count_before': page_count_before,
            'page_count_after': page_count_after,
            'page_size': page_size,
            'main_bytes': main_bytes,
            'wal_bytes': wal_bytes,
            'checkpoint_pending': checkpoint_pending,
        }
