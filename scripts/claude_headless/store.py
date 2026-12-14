"""Claude control facts and transient generation bytes beside independent retained Neon storage."""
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


FORGET_TABLES = ('receipts', 'controls', 'recoveries', 'results', 'stream_ends',
                 'workflowy_invocations', 'background_task_inputs', 'escalations')
# Neon forget preserves the typed session tombstone and versions, not control evidence or byte indexes.
NEON_FORGET_TABLES = ('agy_sends', 'agy_sources', 'agy_delivery', 'agy_live', 'agy_events', 'agy_event_order')
# N2 piece 2 (P4 rev 2.7 §12): observations sit under sid='' and name their owner session; a forget deletes them by
# owner ('cc-' + sid, as observations.py stores it) through this partial expression index. The json_valid guard keeps
# a body another writer stored unreadable insertable (the agenda reads such a row as owing nothing), where a bare
# json_extract index would refuse the write; every query names this exact expression so the index serves it.
OBSERVATION_OWNER = "(CASE WHEN json_valid(body) THEN json_extract(body,'$.owner.session') END)"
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


def _task_tool_key(value):
    """Bind JSON-escaped lone-surrogate identities without refusing otherwise valid native JSON."""
    if not isinstance(value, str):
        return value
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return value.encode('utf-8', 'surrogatepass')
    return value


def _legacy_workflowy_control(raw, rid, generation):
    """Project only the surviving invocation and exact decision, never a legacy permission row."""
    stored = json.loads(raw)
    if not isinstance(stored, dict):
        return None
    if stored.get('storage_version') == 2:
        receipt, association = stored.get('receipt'), stored.get('association')
        if not isinstance(receipt, dict) or not isinstance(association, dict):
            return None
        invocation = dict(association.get('facts') or {})
        invocation['input_raw'] = association.get('input_raw')
        invocation['signature'] = [*(association.get('signature_prefix') or []), invocation['input_raw']]
        request_hash = (stored.get('request_ref') or {}).get('sha256')
    else:
        receipt = stored
        invocation = receipt.get('workflowy_invocation')
        request_hash = receipt.get('request_hash')
        if request_hash is None and isinstance(receipt.get('request_raw'), str):
            request_hash = hashlib.sha256(receipt['request_raw'].encode('utf-8')).hexdigest()
    if (not isinstance(invocation, dict) or not invocation.get('invocation_id')
            or not isinstance(invocation.get('signature'), (list, tuple))
            or len(invocation['signature']) != 3):
        return None
    decision = {key: copy.deepcopy(receipt[key]) for key in
                ('request_cursor', 'decision_generation', 'response_raw') if key in receipt}
    decision.update(request_id=receipt.get('request_id') or rid,
                    decision_generation=receipt.get('decision_generation', generation),
                    request_hash=request_hash, workflowy_invocation=copy.deepcopy(invocation))
    return invocation, decision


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


def background_task_summaries(tasks):
    """Keep task routing facts and small display summaries, never command or tool-input bodies."""
    fields = ('task_id', 'run_id', 'tool_use_id', 'status', 'type', 'subtype', 'is_backgrounded',
              'started_at', 'cursor', 'parent_tool_use_id', 'isSidechain', 'task_type',
              'last_tool_name', 'usage', 'subagent_type', 'spawn_depth')
    return {tid: {key: value for key, value in item.items() if key in fields}
            | {key: item[key].encode('utf-8', 'replace')[:160].decode('utf-8', 'ignore')
               for key in ('description', 'summary') if isinstance(item.get(key), str)}
            for tid, item in tasks.items()}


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
#   comment=Own the shared control-only WAL store and group-sync funnel: Claude typed facts, session-scoped escalations with an atomic legacy-key upgrade, compact billing witnesses and active task inputs, plus five typed Neon control tables with exact Send rehydration and a body-free byte index. Drop dead v1 payloads only after the surviving control transfers.,
# ]
class Store:
    # Stand-in read stores share the same control durability defaults; __init__ sets the same values.
    commit_seq = 0
    sync_hook = None
    raw_hook = None
    created_hook = None
    group_files = None
    defer = 0
    record_filter = None
    # The Catalog can attach inventory and last-write holders independently of the store's control schema.
    inventory = None
    keep_record = None
    journal_hook = None
    journal_commit_hook = None
    observations_indexed = False  # N2: set by observations_owner_index at open; a stand-in store offers no owner deletes
    observations_index_error = None

    def __init__(self, root):
        """Open control storage and atomically upgrade legacy escalation identity to (sid, id)."""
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
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, record TEXT NOT NULL,
          first_turn_at REAL,
          prior_generations_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(prior_generations_json)),
          stdin_closed_generation INTEGER,
          pending_native_requests_json TEXT CHECK(pending_native_requests_json IS NULL OR json_valid(pending_native_requests_json)));
        CREATE TABLE IF NOT EXISTS receipts(sid TEXT, mid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,mid));
        CREATE TABLE IF NOT EXISTS controls(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS escalations(
          id TEXT, sid TEXT NOT NULL, kind TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('open','resolved')),
          detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
          created_at REAL NOT NULL, resolved_at REAL, PRIMARY KEY(sid,id));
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
        CREATE TABLE IF NOT EXISTS background_task_inputs (
          sid TEXT NOT NULL, generation INTEGER NOT NULL, tool_use_id TEXT NOT NULL,
          task_id TEXT, run_id TEXT, tool_name TEXT NOT NULL,
          input_raw TEXT NULL CHECK(input_raw IS NULL OR length(CAST(input_raw AS BLOB)) <= 65536),
          oversize INTEGER NOT NULL DEFAULT 0 CHECK(oversize IN (0, 1)),
          created_at REAL NOT NULL, PRIMARY KEY (sid, generation, tool_use_id));
        CREATE INDEX IF NOT EXISTS background_task_inputs_by_task
          ON background_task_inputs(sid, generation, task_id, run_id) WHERE task_id IS NOT NULL;
        -- One row per native result, written once: its identity (duplicate detection) and, for a background
        -- result (no input, so no receipt holds it), its summary. Never part of the session record.
        CREATE TABLE IF NOT EXISTS results(sid TEXT, identity TEXT, seq INTEGER, background INTEGER, body TEXT,
          parent_tool_use_id TEXT, generation INTEGER,
          PRIMARY KEY(sid,identity));
        CREATE INDEX IF NOT EXISTS results_by_seq ON results(sid, background, seq);
        CREATE TABLE IF NOT EXISTS stream_ends(sid TEXT, generation INTEGER, stream TEXT, end INTEGER NOT NULL,
          PRIMARY KEY(sid, generation, stream));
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
        self.db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('identity', uuid.uuid4().hex))
        self.db.commit()
        self.identity = self.db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
        self.depth = 0          # open batch() levels; writes commit only when the outermost one closes
        self.dirty = {}         # sid -> session record object written at that commit (once per batch)
        self.synced = set()     # raw files whose directory entry this process has fsynced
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
        if any(row['name'] == 'sid' and row['pk'] == 0
               for row in self.db.execute('PRAGMA table_info(escalations)')):
            with self.batch():
                self.db.execute('BEGIN')
                self.db.execute('''CREATE TABLE escalations_new(
                    id TEXT, sid TEXT NOT NULL, kind TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open','resolved')),
                    detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
                    created_at REAL NOT NULL, resolved_at REAL, PRIMARY KEY(sid,id))''')
                self.db.execute('INSERT INTO escalations_new '
                                'SELECT id,sid,kind,status,detail_json,created_at,resolved_at FROM escalations')
                self.db.execute('DROP TABLE escalations')
                self.db.execute('ALTER TABLE escalations_new RENAME TO escalations')
                self.db.execute('CREATE INDEX escalations_by_session ON escalations(sid,status)')
        self.agy_control_schema()
        self.agy_forgotten_schema()
        self.seed_agy_versions()
        self.agy_order_schema()
        self.mark_underived_agy()
        self.db.commit()
        self.phase1_control_schema()
        self.phase2_columns()
        self.older_writer = False
        migrate_at = time.monotonic()
        # Phase 2 facts are already independent. Drop the v1 conversation payload directly,
        # never migrate it through another event or row representation.
        with self.batch():
            self.db.execute('BEGIN')
            for table in ('events', 'working_store', 'rows', 'row_parts', 'row_keys',
                          'row_diagnostics', 'row_incidents', 'row_sets', 'inventory_duplicates_seen'):
                self.db.execute(f'DROP TABLE IF EXISTS {table}')
            self.db.execute("DELETE FROM meta WHERE key IN "
                            "('rows_projection','rows_projection_running','working_store_revision')")
        self.migrate()
        for name in ('rows.sqlite3', 'rows.sqlite3-wal', 'rows.sqlite3-shm'):
            try:
                (self.root / name).unlink()
            except FileNotFoundError:
                pass
        migrate_ms = (time.monotonic() - migrate_at) * 1000
        self.startup_timings = {'store_open_ms': round((time.monotonic() - opened_at) * 1000 - migrate_ms, 3),
                                'migrate_ms': round(migrate_ms, 3)}

    # @beacon[
    #   id=opc@Store.phase1_control_schema,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Atomically preserve compact receipts, active control associations and pending attention escalations before dropping Phase 1 tables; keep session-listed alerts plus orphan and undecodable-session alerts, skip unreadable incident bodies and leave damaged session bytes untouched.,
    # ]
    def phase1_control_schema(self):
        """Transfer surviving controls, including orphan attention evidence, before atomic dead-table removal."""
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        receipt_columns = {r[1] for r in self.db.execute('PRAGMA table_info(receipts)')}
        with self.batch():
            # DDL is transactional only after an explicit BEGIN (batch otherwise begins on first DML).
            self.db.execute('BEGIN')
            if 'incidents' in tables:
                pending = {sid: record.get('pending_escalations') or ()
                           for sid, record, _ in self.session_records()}
                for sid, rid, raw in self.db.execute('SELECT sid,rid,CAST(body AS BLOB) FROM incidents'):
                    if sid in pending and rid not in pending[sid]:
                        continue
                    try:
                        body = decode_incident(json.loads(raw), view='current')
                        escalation = body.get('escalation')
                        if (not isinstance(escalation, dict) or escalation.get('status') != 'pending'
                                or body.get('disposition')):
                            continue
                        values = (rid, sid, body['category'], 'open', json.dumps(body, ensure_ascii=False),
                                  float(body['time']), None)
                    except (ValueError, TypeError, KeyError, RecursionError):
                        continue  # Only this unreadable incident is skipped; valid siblings still transfer.
                    self.db.execute('INSERT INTO escalations VALUES (?,?,?,?,?,?,?) '
                                    'ON CONFLICT(sid,id) DO NOTHING', values)
            # [ap:OTSWQ1]: preserve only active invocation identity, not permissions or historical generations.
            if 'permissions' in tables:
                columns = {row[1] for row in self.db.execute('PRAGMA table_info(permissions)')}
                if {'sid', 'generation', 'rid', 'body'} <= columns:
                    for sid, record, _ in self.session_records():
                        generation = record.get('generation') or 0
                        if (type(generation) is not int or generation < 1
                                or record.get('owner') == 'gone' or record.get('archived')
                                or record.get('state') in ('exited', 'ended', 'closed')):
                            continue
                        for rid, raw in self.db.execute(
                                'SELECT rid,body FROM permissions WHERE sid=? AND generation=? ORDER BY rowid',
                                (sid, generation)):
                            try:
                                control = _legacy_workflowy_control(raw, rid, generation)
                            except (ValueError, TypeError, AttributeError):
                                continue
                            if control is not None:
                                invocation, decision = control
                                self.workflowy_invocation_put(sid, generation, invocation, decision=decision)
            self.db.execute('DROP TABLE IF EXISTS permissions')
            for table in ('incidents', 'watch_coverage', 'watch_notices', 'row_sets'):
                self.db.execute(f'DROP TABLE IF EXISTS {table}')
            self.db.execute("DELETE FROM meta WHERE key='stream_ends_through'")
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
                    queued = int(seq is not None)
                    highest = max(highest, seq or 0)
                    packed, sha = self._receipt_storage(body)
                    self.db.execute('INSERT INTO receipts_new VALUES (?,?,?,?,?,?,?)',
                                    (sid, mid, packed, sha, queued, seq,
                                     float(body.get('accepted_at') or body.get('time') or now)))
                previous = self.db.execute("SELECT value FROM meta WHERE key='receipt_seq'").fetchone()
                highest = max(highest, int(previous[0]) if previous else 0)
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

    # @beacon[
    #   id=opc@Store.admit_receipt,
    #   slice_labels=opc-host-store,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Increment monotonic meta.receipt_seq, persist one queued Claude receipt with accepted_seq and stamp sessions.first_turn_at inside the caller's Store.batch before stdin enqueue.,
    # ]
    def admit_receipt(self, sid, mid, body):
        """Allocate acceptance order and stamp the first input inside the caller's admission transaction."""
        if not self.depth:
            raise RuntimeError('receipt admission requires Store.batch')
        seq = int(self.db.execute("SELECT value FROM meta WHERE key='receipt_seq'").fetchone()[0]) + 1
        self.db.execute("UPDATE meta SET value=? WHERE key='receipt_seq'", (str(seq),))
        self.put('receipts', sid, body, mid)
        self.db.execute('UPDATE receipts SET queued=1, accepted_seq=? WHERE sid=? AND mid=?', (seq, sid, mid))
        self.mark_first_turn(sid, body.get('accepted_at') or body.get('time'))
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

    # @beacon[
    #   id=opc@Store.phase2_columns,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Idempotently add surviving control columns to sessions (first_turn_at, prior_generations_json, stdin_closed_generation, pending_native_requests_json), results and receipts, and drop legacy task_inputs.,
    # ]
    def phase2_columns(self):
        """Idempotent additive columns precede every session or result migration write."""
        additions = {
            'sessions': {'first_turn_at': 'REAL', 'prior_generations_json':
                         "TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(prior_generations_json))",
                         'stdin_closed_generation': 'INTEGER', 'pending_native_requests_json':
                         'TEXT CHECK(pending_native_requests_json IS NULL OR json_valid(pending_native_requests_json))'},
            'results': {'parent_tool_use_id': 'TEXT', 'generation': 'INTEGER'},
            'receipts': {'generation': 'INTEGER', 'delivered_kind': 'TEXT', 'is_primary': 'INTEGER',
                         'delivered_seq': 'INTEGER'},
        }
        for table, columns in additions.items():
            existing = {row[1] for row in self.db.execute(f'PRAGMA table_info({table})')}
            for name, definition in columns.items():
                if name not in existing:
                    self.db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
        self.db.execute('DROP TRIGGER IF EXISTS task_inputs_uncovered')
        self.db.execute('DROP TABLE IF EXISTS task_inputs')
        self.db.commit()


    def _write_session(self, sid, record, text):
        """The shared record write preserves typed control facts and compact historical billing evidence."""
        pending = json.dumps(record.get('pending_native_requests') or {}, ensure_ascii=False, separators=(',', ':'))
        first = record.get('first_turn_at') or record.get('last_input_at')
        self.db.execute(
            'INSERT INTO sessions(sid,record,first_turn_at,pending_native_requests_json) VALUES (?,?,?,?) '
            'ON CONFLICT(sid) DO UPDATE SET record=excluded.record, '
            'first_turn_at=COALESCE(sessions.first_turn_at,excluded.first_turn_at), '
            'pending_native_requests_json=excluded.pending_native_requests_json', (sid, text, first, pending))

    def mark_first_turn(self, sid, at=None):
        self.db.execute('UPDATE sessions SET first_turn_at=COALESCE(first_turn_at,?) WHERE sid=?',
                        (time.time() if at is None else at, sid))

    def control_seq(self, cursor):
        """Validate a control cursor without asking the conversation journal for its head."""
        identity, tail = cursor.rsplit(':', 1)
        if identity != self.identity or not tail.isdigit():
            raise ValueError('foreign or invalid durable cursor')
        return int(tail)

    def generation_auth_entries(self, sid):
        row = self.db.execute('SELECT prior_generations_json FROM sessions WHERE sid=?', (sid,)).fetchone()
        return json.loads(row[0]) if row else []

    def upsert_generation_auth(self, sid, generation, started_at, ended_at, request_id, witness):
        """One compact, ordered generation entry; never overwrite an already verified witness."""
        entries = self.generation_auth_entries(sid)
        entry = next((item for item in entries if item['generation'] == generation), None)
        if entry is None:
            entry = {'generation': generation, 'started_at': started_at, 'ended_at': ended_at,
                     'initialize_request_id': request_id, 'auth_witness': witness}
            entries.append(entry)
        else:
            if not entry.get('auth_witness'):
                entry.update(auth_witness=witness, initialize_request_id=request_id)
            if entry.get('started_at') is None:
                entry['started_at'] = started_at
            if ended_at is not None:
                entry['ended_at'] = ended_at
        self.db.execute('UPDATE sessions SET prior_generations_json=? WHERE sid=?',
                        (json.dumps(sorted(entries, key=lambda item: item['generation']),
                                    ensure_ascii=False, separators=(',', ':')), sid))
        self.commit()
        return entry

    def stamp_generation_end(self, sid, generation, ended_at):
        entries = self.generation_auth_entries(sid)
        for entry in entries:
            if entry['generation'] == generation:
                entry['ended_at'] = ended_at
        self.db.execute('UPDATE sessions SET prior_generations_json=? WHERE sid=?',
                        (json.dumps(entries, ensure_ascii=False, separators=(',', ':')), sid))
        self.commit()

    # @beacon[
    #   id=opc@Store.inputs,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Page accepted queued Claude inputs through the receipt acceptance index between exact message IDs; missing or forgotten endpoints and sessions report incomplete with no journal fallback.,
    # ]
    def inputs(self, sid, seen=None, newest=None, after_seq=None, limit=200):
        """Read-only acceptance interval, with a stable newest endpoint on every page."""
        unavailable = {'complete': False, 'inputs': [], 'has_more': False, 'next_after_seq': None}
        record = self.get('sessions', sid)
        if record is None or record.get('forgotten') or record.get('archived'):
            return unavailable
        bounds = []
        for mid in (seen, newest):
            row = self.db.execute('SELECT accepted_seq FROM receipts WHERE sid=? AND mid=? AND queued=1 '
                                  'AND accepted_seq IS NOT NULL', (sid, mid)).fetchone() if mid is not None else None
            if mid is not None and row is None:
                return unavailable
            bounds.append(row[0] if row else None)
        lower, upper = bounds
        if lower is not None and upper is not None and lower > upper:
            return unavailable
        conditions, args = ['sid=?', 'queued=1', 'accepted_seq IS NOT NULL', 'accepted_seq>?'], [
            sid, max(lower or 0, after_seq or 0)]
        if upper is not None:
            conditions.append('accepted_seq<=?')
            args.append(upper)
        rows = self.db.execute('SELECT mid,accepted_seq,generation,body FROM receipts WHERE '
            + ' AND '.join(conditions) + ' ORDER BY accepted_seq ASC LIMIT ?', (*args, max(1, int(limit)) + 1)).fetchall()
        selected = rows[:max(1, int(limit))]
        inputs = []
        for row in selected:
            body = json.loads(row['body'])
            inputs.append({'id': row['mid'], 'accepted_seq': row['accepted_seq'], 'generation': row['generation'],
                           'status': body.get('status'), 'stamp': body.get('stamp'), 'read': True})
        more = len(rows) > len(selected)
        return {'complete': True, 'inputs': inputs, 'has_more': more,
                'next_after_seq': selected[-1]['accepted_seq'] if more else None}

    # @beacon[
    #   id=opc@Store.retire_generation,
    #   slice_labels=opc-host-store,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=In a deferred Store.batch on Claude generation exit, wipe workflowy_invocations, background_task_inputs, sessions.pending_native_requests_json and terminal controls for that generation.,
    # ]
    def retire_generation(self, sid, generation):
        """Generation exit wipes active invocation, task-input and pending-request facts and terminal controls."""
        with self.batch(defer_sync=True):
            self._retire_generation_rows(sid, generation)

    def _retire_generation_rows(self, sid, generation):
        """Wipe active invocation, background input and pending request state on generation exit."""
        self.db.execute('DELETE FROM workflowy_invocations WHERE sid=? AND generation=?', (sid, generation))
        self.db.execute('DELETE FROM background_task_inputs WHERE sid=? AND generation=?', (sid, generation))
        self.db.execute("UPDATE sessions SET pending_native_requests_json=NULL WHERE sid=? "
                        "AND json_extract(record,'$.generation')=?", (sid, generation))
        self.db.execute(
            "DELETE FROM controls WHERE sid=? AND json_extract(body,'$.generation')=? AND ("
            "json_extract(body,'$.response') IS NOT NULL OR json_extract(body,'$.responded')=1 OR "
            "json_extract(body,'$.status') IN "
            "('success','error','replied','applied','no_op_applied','superseded','refused',"
            "'unsupported','cancelled','withheld','uncertain','mismatch'))", (sid, generation))

    # @beacon[
    #   id=opc@Store.meta_get,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Read and JSON-decode one key from host.sqlite3 meta(key, value), returning default when absent or undecodable.,
    # ]
    def meta_get(self, key, default=None):
        """Read one JSON-encoded host lifecycle key from the existing ``meta(key, value)`` table (§5.3)."""
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        if row is None or row[0] is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default

    # @beacon[
    #   id=opc@Store.meta_set,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=JSON-encode and upsert one key into host.sqlite3 meta(key, value) inside Store.batch (optional defer_sync; meta_put immediately below is its durable defer_sync=False wrapper).,
    # ]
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
    #   comment=Move only surviving embedded result copies from old session records once, retaining unreadable bytes and the existing completion marker; no retired event or row table participates.,
    # ]
    def migrate(self):
        """Move surviving embedded result copies once, preserving unreadable session bytes.

        The existing completion marker prevents a history scan at ordinary startup. This upgrade
        never queries or migrates the retired conversation tables.
        """
        scanned = self.db.execute("SELECT 1 FROM meta WHERE key='migration_unit2_scanned'").fetchone()
        if scanned is not None and not self.older_writer:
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
                    self.db.execute('INSERT OR IGNORE INTO results(sid,identity,seq,background,body) VALUES (?,?,?,?,?)',
                                    (sid, str(identity), None, 0, None))
                for summary in record.pop('synthetic_results', None) or []:
                    cursor = str(summary.get('cursor') or '')
                    tail = cursor.rsplit(':', 1)[-1]
                    self.db.execute('INSERT OR IGNORE INTO results(sid,identity,seq,background,body) VALUES (?,?,?,?,?)',
                                    (sid, 'legacy-background:' + cursor, int(tail) if tail.isdigit() else None, 1,
                                     json.dumps(summary, ensure_ascii=False)))
            except (ValueError, TypeError, AttributeError):
                continue  # a record this cannot read stays as it is (reconstruction marks it); never a failed start
            self.db.execute('UPDATE sessions SET record=? WHERE sid=?', (json.dumps(record, ensure_ascii=False), sid))
            moved += 1
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('migration_unit2_scanned', json.dumps(
            {'at': time.time(), 'moved': moved, 'seconds': round(time.monotonic() - started, 3)})))
        if not moved:
            self.commit()  # the scan's done mark alone (line E): the next open reads no record for it
            return
        done = {'at': time.time(), 'result_copies_moved_from_records': moved,
                'result_copies_seconds': round(time.monotonic() - started, 3)}
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('migration_unit2', json.dumps(done)))
        self.db.commit()
        print(f'claude host store: one-time migration {json.dumps(done)}', file=sys.stderr, flush=True)


    def _store_epoch(self):
        row = self.db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
        return str(row[0]) if row is not None and row[0] is not None else '0'


    # @beacon[
    #   id=opc@Store.batch,
    #   slice_labels=opc-basic,opc-host-store,
    #   kind=ast,
    #   comment=Commit direct control facts and dirty session columns once per outer transaction, then publish caches, Catalog, agenda and group-sync hooks; rollback leaves no partial control projection.,
    # ]
    @contextmanager
    def batch(self, defer_sync=False):
        """Commit direct control state once per outer batch, then publish caches and durability hooks.

        An exception rolls back all typed projection and invalidates cached records. Catalog and agenda
        hear the same committed or rolled-back outcome. Deferred group-sync work keeps its existing
        acknowledgement barrier; no conversation event allocation or row-health cache participates.
        """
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
                self._write_session(sid, record, text)
                if record.get('owner') == 'gone' or record.get('state') in ('exited', 'ended', 'closed'):
                    self._retire_generation_rows(sid, record.get('generation'))
                if self.record_hook is not None:
                    self.record_hook(sid, record, text)  # the Catalog's card, in this same transaction
                written.append((sid, text))
            self.db.commit()
        except BaseException:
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
            self.commit_seq += 1
            if self.sync_hook is not None:
                self.sync_hook(defer_sync or self.defer > 0)  # outside the try: an error here is no rollback
            if self.agy_card_hook is not None:
                for host_uuid in sorted(getattr(self, 'agy_wakes', ())):
                    self.agy_card_hook(host_uuid)
        finally:
            self.depth = 0
            self.dirty.clear()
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
    #   slice_labels=opc-basic,opc-host-store,opc-stores,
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
    #   comment=In one explicit Store.batch transaction create five typed Neon control tables, transfer surviving controls with exact Send packing, verify counts and drop agy_records before creating the receipt acceptance index on agy_sends; both indexed readers work at the first commit, and dead native bodies never migrate.,
    # ]
    def agy_control_schema(self):
        """Atomically transfer v1 controls and replace their index only after the legacy table releases its name."""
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
            self.db.execute('CREATE INDEX IF NOT EXISTS agy_receipts_by_acceptance '
                            'ON agy_sends(host_uuid,accepted_at,message_uuid)')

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

    # @beacon[
    #   id=opc@Store.agy_retire,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Delete closed-generation Neon agy_live rows (hook, hook_sha, batch and control only) inside the caller's batch carrying record.retired and advance agy_versions.records_version directly without marking cards.,
    # ]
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
    #   comment=Read and decode every matching typed Neon control row unpaged through the shared decoder in rowid order; kind and optional owner constrain the query, with no native-body kind or dropped-table fallback.,
    # ]
    def agy_records(self, kind, host_uuid=None):
        """Complete matching records or an explicit decode error; never a cropped inventory."""
        return agy_reads.records(self.db, kind, host_uuid)

    # @beacon[
    #   id=opc@Store.agy_event,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Append an independent Neon event with owner, generation and clock in a deferred batch so group sync covers it on the log round rather than inline; an enclosing batch owns its commit. These cursors never enter Claude tables or FORGET_TABLES.,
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
    #   comment=Write keyed control state and typed receipt delivery facts; session upserts preserve generation billing witnesses and control columns while coalescing records and preserving Catalog and agenda publication at commit.,
    # ]
    def put(self, table, sid, body, key=None):
        if table == 'sessions' and self.depth:
            self.dirty[sid] = body  # written once, at the batch's commit
            return
        hook_body = body
        if table == 'receipts':
            data, sha = self._receipt_storage(body)
            self.db.execute(
                'INSERT INTO receipts(sid,mid,body,body_sha256,created_at,generation,delivered_kind,is_primary,delivered_seq) '
                'VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(sid,mid) DO UPDATE SET body=excluded.body, '
                'body_sha256=excluded.body_sha256, generation=excluded.generation, '
                'delivered_kind=excluded.delivered_kind, is_primary=excluded.is_primary, delivered_seq=excluded.delivered_seq',
                (sid, key, data, sha, float(body.get('accepted_at') or body.get('time') or time.time()),
                 body.get('generation'), body.get('delivered_kind'), body.get('is_primary'), body.get('delivered_seq')))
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
            self._write_session(sid, body, data)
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
        """Committed writes update the held inventory in table order: UPSERT updates keep their position,
        and new sessions append. Session rowids do not change merely because a record was updated.
        Under group sync (a ``record_filter``), a live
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

    def put_result(self, sid, identity, cursor, background, summary=None, *, parent_tool_use_id=None, generation=None):
        """Keep result identity, primary scope and generation independent of the event journal.

        A background summary is filled by its second call; user summaries live on their receipts.
        """
        body = json.dumps(summary, ensure_ascii=False) if background and summary is not None else None
        if generation is None:
            generation = (self.get('sessions', sid) or {}).get('generation')
        self.db.execute('INSERT INTO results(sid,identity,seq,background,body,parent_tool_use_id,generation) '
                        'VALUES (?,?,?,?,?,?,?) ON CONFLICT(sid, identity) DO UPDATE SET '
                        'body=excluded.body WHERE excluded.body IS NOT NULL',
                        (sid, identity, self.control_seq(cursor), 1 if background else 0, body,
                         parent_tool_use_id, generation))
        if parent_tool_use_id is None:
            self.mark_first_turn(sid)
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

    # @beacon[
    #   id=opc@Store.capture_background_inputs,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Keep exact lexical Bash and explicit background tool inputs once in the active generation table, with UTF-8 byte enforcement and task/run correlation; never put full inputs on session records.,
    # ]
    def capture_background_inputs(self, sid, generation, event, text, tasks):
        """Primary assistant tool uses only; task levels can arrive before or after the input."""
        if (event.get('type') != 'assistant' or event.get('parent_tool_use_id') is not None
                or event.get('isSidechain') is True):
            return
        from .wire import array_items_raw
        blocks = (event.get('message') or {}).get('content')
        if not isinstance(blocks, list):
            return
        raw = member_raw(text, 'message', 'content')
        for block, block_text in array_items_raw(raw):
            if (not isinstance(block, dict) or block.get('type') != 'tool_use'
                    or not isinstance(block.get('id'), str) or not isinstance(block.get('input'), dict)
                    or not isinstance(block.get('name'), str)):
                continue
            if block['name'] != 'Bash' and block['input'].get('run_in_background') is not True:
                continue
            payload = member_raw(block_text, 'input')
            oversize = int(len(payload.encode('utf-8')) > 65536)
            task_id, task = next(((tid, item) for tid, item in tasks.items()
                                 if item.get('tool_use_id') == block['id']), (None, {}))
            self.db.execute(
                'INSERT INTO background_task_inputs VALUES (?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(sid,generation,tool_use_id) DO UPDATE SET '
                'task_id=COALESCE(excluded.task_id,background_task_inputs.task_id), '
                'run_id=COALESCE(excluded.run_id,background_task_inputs.run_id)',
                (sid, generation, _task_tool_key(block['id']), _task_tool_key(task_id),
                 _task_tool_key(task.get('run_id')), _task_tool_key(block['name']),
                 None if oversize else payload, oversize, time.time()))

    def correlate_background_inputs(self, sid, generation, tasks):
        for task_id, task in tasks.items():
            if task.get('tool_use_id'):
                self.db.execute('UPDATE background_task_inputs SET task_id=?,run_id=? '
                                'WHERE sid=? AND generation=? AND tool_use_id=?',
                                (_task_tool_key(task_id), _task_tool_key(task.get('run_id')),
                                 sid, generation, _task_tool_key(task['tool_use_id'])))

    # @beacon[
    #   id=opc@Store.get_background_task_input,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Read an exact active-generation tool input or unique task/run binding from its dedicated table; oversize payloads remain explicit and no event or raw-file fallback exists.,
    # ]
    def get_background_task_input(self, sid, generation, tool_use_id=None, *, task_id=None, run_id=None):
        if tool_use_id is not None:
            rows = self.db.execute('SELECT * FROM background_task_inputs WHERE sid=? AND generation=? '
                                   'AND tool_use_id=?', (sid, generation, _task_tool_key(tool_use_id))).fetchall()
        elif task_id is not None:
            rows = self.db.execute('SELECT * FROM background_task_inputs WHERE sid=? AND generation=? '
                                   'AND task_id=? AND run_id IS ?',
                                   (sid, generation, _task_tool_key(task_id), _task_tool_key(run_id))).fetchall()
        else:
            return None
        if len(rows) != 1:
            return None
        item = dict(rows[0])
        for key in ('tool_use_id', 'task_id', 'run_id', 'tool_name'):
            if isinstance(item[key], bytes):
                item[key] = item[key].decode('utf-8', 'surrogatepass')
        return item

    def advance_stream(self, sid, generation, stream, end):
        self.db.execute('INSERT INTO stream_ends(sid,generation,stream,end) VALUES (?,?,?,?) '
                        'ON CONFLICT(sid,generation,stream) DO UPDATE SET end=MAX(stream_ends.end,excluded.end)',
                        (sid, generation, stream, end))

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
    #   comment=Append retained bytes through the shared sync hook and update Claude generation stream extents directly in the caller transaction; Neon paths remain unchanged and no event aggregation supplies a checkpoint.,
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
        if (path.name == stream + '.bin' and path.parent.name.startswith('g')
                and path.parent.name[1:].isdigit() and path.parent.parent.parent == self.root):
            self.advance_stream(path.parent.parent.name, int(path.parent.name[1:]), stream, offset + len(data))
        return offset

    def sync_raw(self, path, stream, fd):
        """A retained raw file's sync, for bytes appended to ``path`` (open on ``fd``): the group raw hook takes it into
        the next log round, which syncs it before the log sync that covers any commit naming them; with no hook, or
        one that declines, it is fsynced here. Also for a file another writer appends (a Neon channel file the
        native process writes, read up to here)."""
        if self.raw_hook is None or not self.raw_hook(path, stream):
            os.fsync(fd)


    def cursor(self, seq):
        return f'{self.identity}:{seq}'

    def parse_cursor(self, cursor):
        """Validate a stored control reference without a retired conversation journal."""
        return 0 if cursor is None else self.control_seq(cursor)


    # @beacon[
    #   id=opc@Store.raw,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Return typed unavailability for retired conversation cursors without querying an event table or opening generation output; active control requests use their persisted raw coordinates.,
    # ]
    def raw(self, cursor, start=0, length=1024*1024):
        """Conversation raw cursors are retired; native JSONL owns conversation reads."""
        self.parse_cursor(cursor)
        raise coded(ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
                    {'cursor': cursor, 'reason': 'conversation_source_retired'})

    # @beacon[
    #   id=opc@Store.raw_frames,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Report retired conversation frame references as unavailable without a legacy table or stdout read; preserves the batch reply shape for observations of missing output.,
    # ]
    def raw_frames(self, cursors, budget=4*1024*1024):
        """No exited-generation stdout file is needed to report unavailable frames."""
        if not isinstance(cursors, list):
            raise ValueError('cursors must be a list')
        return {'frames': {}, 'remaining': [], 'skipped': [
            {'cursor': cursor, 'reason': 'raw-unavailable'} for cursor in cursors]}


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
