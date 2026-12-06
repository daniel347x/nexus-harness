"""Append-only bytes + FULL-synchronous SQLite index/projections, private to the host."""
import base64
from contextlib import ExitStack, contextmanager
import errno
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid


FORGET_TABLES = ('events', 'receipts', 'permissions', 'controls', 'incidents', 'recoveries', 'results',
                 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets', 'stream_ends', 'task_inputs')
JUNK_TABLES = ('row_sets', 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')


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


def private_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    sync_directory(Path(path).parent)


# @beacon[
#   id=opc@RowSetCounters,
#   slice_labels=opc-rows,
#   kind=ast,
#   comment=Committed in-memory row-set metadata and exact event debt: one initial pending-range recount, then only changed sets and newly appended or projected index ranges; Store.batch publishes after commit and discards rollback touches, including bounded forget deletions.,
# ]
class RowSetCounters:
    """Small committed projections, never row-set bodies or history work on a health read.

    Each entry is (status, built_through, pending event count, event head). Global seqs
    bound index ranges; their difference is never used as an event count. Only the
    initial load (or a newly created set) counts its whole unprojected suffix.
    """
    def __init__(self, store):
        self.store = store
        self.states, self.built_through, self.unreadable = {}, {}, {}
        self.remaining_sessions = self.behind_sets = self.behind_events = 0
        for sid, body in store.db.execute("SELECT sid, body FROM row_sets WHERE sid!=''").fetchall():
            try:
                state = json.loads(body)
                status, built = state['status'], state['built_through']
                if type(built) is not int:
                    raise TypeError('row-set watermark is not an integer')
            except (ValueError, TypeError, KeyError, RecursionError):
                state = self.isolate(sid)
                if state is None:
                    continue
                status, built = state['status'], state['built_through']
            head = self.head(sid)
            self.replace(sid, (status, built, self.count(sid, built), head))

    def isolate(self, sid):
        """A set whose metadata this load cannot read, damaged since the requeue last ran (the open-time requeue runs
        only when sets can be behind, [ap:BQKQDF] 87(6)): ``SqliteRows.requeue`` for that set alone makes it the
        persisted unreadable fact the requeue makes of unusable metadata, never a failed open (line E, slice 8)."""
        from .rows import SqliteRows
        with self.store.batch():
            SqliteRows.requeue(self.store, sid)
        row = self.store.db.execute('SELECT body FROM row_sets WHERE sid=?', (sid,)).fetchone()
        return json.loads(row[0]) if row else None

    def head(self, sid):
        return self.store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid,)).fetchone()[0]

    def count(self, sid, after, through=None):
        sql, args = 'SELECT COUNT(*) FROM events WHERE sid=? AND seq>?', (sid, after)
        if through is not None:
            sql, args = sql + ' AND seq<=?', (*args, through)
        return self.store.db.execute(sql, args).fetchone()[0]

    def replace(self, sid, entry):
        previous = self.states.pop(sid, None)
        for value, sign in ((previous, -1), (entry, 1)):
            if value is not None:
                status, _, pending, _ = value
                behind = status in ('queued', 'running')
                self.remaining_sessions += sign * (status != 'complete')
                self.behind_sets += sign * behind
                self.behind_events += sign * pending * behind
        execution = 'cc-' + sid
        self.built_through.pop(execution, None)
        self.unreadable.pop(execution, None)
        if entry is not None:
            self.states[sid] = entry
            self.built_through[execution] = entry[1]
            if entry[0] == 'unreadable':
                self.unreadable[execution] = None

    def update(self, sids, deleted):
        """Read each touched set's final SQL state, so projection SAVEPOINT rollbacks count too."""
        for sid in sids:
            row = self.store.db.execute('SELECT body FROM row_sets WHERE sid=?', (sid,)).fetchone()
            if row is None:
                self.replace(sid, None)
                continue
            state = json.loads(row[0])
            built, previous = state['built_through'], self.states.get(sid)
            head = self.head(sid)
            if previous is None:
                pending = self.count(sid, built)
            else:
                _, old_built, pending, old_head = previous
                # A native read adds only its new range. A backfill page consumes only
                # its bounded prefix, never COUNTs the still-large suffix every page.
                if head > max(old_head, old_built):
                    pending += self.count(sid, max(old_head, old_built), head)
                pending -= deleted.get(sid, 0)
                if built > old_built:
                    pending -= self.count(sid, old_built, built)
                elif built < old_built:
                    pending += self.count(sid, built, old_built)
            self.replace(sid, (state['status'], built, pending, head))


# @beacon[
#   id=opc@ClaudeEventStore,
#   slice_labels=opc-basic,opc-host-store,
#   kind=ast,
#   comment=Own host.sqlite3 in WAL mode with inline FULL durability or installed group-sync hooks: Claude operating journals and raw-backed row structure, plus separate Neon records and versions on the same commit funnel. Catalog and agenda attach derived hooks; raw generation files remain separate from database rows.,
# ]
class Store:
    # Line R2's five seams as class defaults ([ap:BQKQDF] 111): a Store built without __init__ (R1's projector
    # stand-in, item 37, or any other) commits inline exactly as before R2; __init__ sets the same values.
    commit_seq = 0
    sync_hook = None
    raw_hook = None
    defer = 0
    record_filter = None
    # Line E's two record holders (slice 6), the same defaults __init__ sets: no inventory, no kept last writes; and the
    # rows mode an open could know (slice 8): a Store built without __init__ keeps today's inline row work.
    inventory = None
    keep_record = None
    rows_open_mode = 'inline'
    journal_hook = None
    journal_commit_hook = None

    def __init__(self, root):
        opened_at = time.monotonic()
        self.root = private_dir(root)
        self.db = sqlite3.connect(self.root / 'host.sqlite3')
        (self.root / 'host.sqlite3').chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        indexed = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='events_by_session'").fetchone()
        started = time.monotonic()
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipts(sid TEXT, mid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,mid));
        CREATE TABLE IF NOT EXISTS permissions(sid TEXT, generation INTEGER, rid TEXT,
          body TEXT NOT NULL, PRIMARY KEY(sid,generation,rid));
        CREATE TABLE IF NOT EXISTS controls(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS incidents(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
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
        CREATE TABLE IF NOT EXISTS row_sets(sid TEXT PRIMARY KEY, body TEXT NOT NULL);
        -- Antigravity uses this same connection and commit funnel, never Claude's
        -- sessions, Catalog hooks, rows, account walks or effects receipts.
        CREATE TABLE IF NOT EXISTS agy_records(
          kind TEXT NOT NULL, host_uuid TEXT NOT NULL, record_key TEXT NOT NULL,
          body TEXT NOT NULL, PRIMARY KEY(kind,host_uuid,record_key));
        CREATE INDEX IF NOT EXISTS agy_records_by_owner ON agy_records(host_uuid,kind);
        CREATE INDEX IF NOT EXISTS agy_records_by_role
          ON agy_records(json_extract(body,'$.role'),host_uuid)
          WHERE kind='execution' AND record_key='';
        CREATE TABLE IF NOT EXISTS agy_events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, host_uuid TEXT NOT NULL,
          generation INTEGER NOT NULL, time REAL NOT NULL, kind TEXT NOT NULL,
          body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS agy_events_by_owner ON agy_events(host_uuid,seq);
        CREATE TABLE IF NOT EXISTS agy_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agy_versions(
          host_uuid TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL,
          program TEXT, socket TEXT, parent TEXT);
        CREATE INDEX IF NOT EXISTS agy_versions_by_version ON agy_versions(version,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_program ON agy_versions(program,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_socket ON agy_versions(socket,host_uuid);
        CREATE INDEX IF NOT EXISTS agy_versions_by_parent ON agy_versions(parent,host_uuid);
        INSERT OR IGNORE INTO agy_meta VALUES ('version','0');
        ''')
        self.seed_agy_versions()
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
        self.older_writer = False  # set by migrate_rows when it distrusts the stream-end cache: startup walks every record
        self.rows_open_mode = self.open_rows_mode()  # this start's rows mode, as far as an open can know it (line E)
        migrate_at = time.monotonic()
        self.migrate(indexing)
        migrate_ms = (time.monotonic() - migrate_at) * 1000
        if self.rows_open_mode != 'file':
            self.row_counters()  # inline: one committed metadata/pending-range recount after startup requeue
        # File mode (line R1, R1.10's first request): the legacy row tables are frozen and the Projector reports the
        # rows, so the store keeps no row counters and tracks no row touches.
        self.startup_timings = {'store_open_ms': round((time.monotonic() - opened_at) * 1000 - migrate_ms, 3),
                                'migrate_ms': round(migrate_ms, 3)}

    def row_counters(self):
        """The committed row-health projection, filled at an inline open or after a failed cache update (file mode
        fills none: ``Host.rows_health`` reads the Projector's report)."""
        if self._rows_counters is None:
            self._rows_counters = RowSetCounters(self)
        return self._rows_counters

    # @beacon[
    #   id=opc@Store.migrate,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=One-time store upgrade on open, journaled in existing meta and the service log: index and old result copies move to their rows; invalid UTF-8, JSON or non-object records are read as bytes and left untouched, never a failed start. The result-copy scan reads every record once per store (meta.migration_unit2_scanned marks it done), again only after an older writer: never at an ordinary open.,
    # ]
    def migrate(self, indexing):
        """One-time store upgrades, journaled in ``meta`` and the service log: the events index (built on first open)
        and the result copies a session record used to carry (``result_identities``, ``synthetic_results``), moved
        into their own rows. On a copy of the live store (787K events, 72 records): about 0.6 s for the index, 16 ms
        for the result copies. The copies' scan reads every record, so it runs once per store: its completion is
        marked in ``meta`` (``migration_unit2_scanned``, a key of its own: the Catalog watches ``migration_unit2``,
        which names records rewritten in place), and only an older writer (``older_writer``) makes it run again
        (line E, slice 7: no history scan at an ordinary open; no host since the move writes a copy)."""
        self.migrate_rows()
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

    # @beacon[
    #   id=opc@Store.migrate_rows,
    #   slice_labels=opc-rows,opc-basic,
    #   kind=ast,
    #   comment=Detect older event writers and invalidate only derived stream ends for lazy reseeding. Requeue legacy row sets only on inline activation, after an older writer or after file mode; ordinary opens and file-mode starts do not scan event history.,
    # ]
    def migrate_rows(self):
        """Distrust stream ends after an older writer; requeue the legacy row sets only when they can be behind.

        Every event from this version advances stream_ends_through in its own transaction. A larger
        event head therefore proves a writer that did not maintain the cache. Drop only those derived
        ends, never evidence: index_raw_gaps will seed each missing stream once. Deletion can lower the
        event head, so a watermark beyond it is still valid (SQLite never reuses committed event seqs).

        The requeue reads every known sid and one body each, so it runs only when a set can be behind its events
        (line E, slice 8): inline, at the rows schema's first registration (the seed), after an older writer, or when
        the previous run was in file mode (``meta.rows_projection_running``: its events never reached the legacy
        sets), which keeps R1.6's way back to inline ([ap:BQKQDF] 87(6)). An inline run projects every event in its
        own transaction, so after one nothing is behind. In file mode never (R1.10's first request): the legacy
        tables are frozen and the Projector's legacy-debt pass reads them.
        """
        from .rows import SqliteRows
        started = time.monotonic()
        registered = self.db.execute("SELECT value FROM meta WHERE key='row_schema'").fetchone()
        previous = self.db.execute("SELECT value FROM meta WHERE key='rows_projection_running'").fetchone()
        with self.batch():
            newest = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
            through = self.db.execute("SELECT value FROM meta WHERE key='stream_ends_through'").fetchone()
            if through is None or not str(through[0]).isdigit() or int(through[0]) < newest:
                self.older_writer = True
                self.db.execute('DELETE FROM stream_ends')
                self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('stream_ends_through', str(newest)))
            seeding = registered is None and self.rows_open_mode != 'file'
            if self.rows_open_mode != 'file' and (seeding or self.older_writer
                                                  or (previous is not None and previous[0] == 'file')):
                queued = SqliteRows.requeue(self)
            else:
                queued = 0
            if seeding:
                done = {'at': time.time(), 'queued_sessions': queued,
                        'seed_seconds': round(time.monotonic() - started, 6)}
                self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('row_schema', '1'))
                self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('migration_rows', json.dumps(done)))
        if seeding:
            print(f'claude host store: rows migration {json.dumps(done)}', file=sys.stderr, flush=True)

    def open_rows_mode(self):
        """This start's rows mode as an open can know it, before any attach ([ap:BQKQDF] 85(4), 87(9)): line R1's
        scratch start override where ``projector.current_override()`` reports one, else ``meta.rows_projection``
        (absent: ``inline``). ``CLAUDE_HOST_ROWS`` is honoured only through that override; R1's rule for the mode stays
        in R1's file. A process that never imported the projector has set no override."""
        projector = sys.modules.get(__name__.rpartition('.')[0] + '.projector')
        override = projector.current_override() if projector is not None else None
        if override in ('inline', 'file'):
            return override
        row = self.db.execute("SELECT value FROM meta WHERE key='rows_projection'").fetchone()
        return row[0] if row is not None and row[0] in ('inline', 'file') else 'inline'

    def rows_in_file(self):
        """Whether this run's rows are the Projector's (line R1's file mode): the mode its attach set on this store, or
        before that the one this open read. Then the store tracks no row touches (R1.10's first request)."""
        mode = getattr(self, 'rows_projection', None)
        return (self.rows_open_mode if mode is None else mode) == 'file'

    # @beacon[
    #   id=opc@Store.batch,
    #   slice_labels=opc-basic,opc-host-store,
    #   kind=ast,
    #   comment=Commit one outer transaction for events, effects, derived hooks and each dirty Claude record once; nested batches do not commit. Publish caches and counters only after commit, then call sync_hook with the explicit deferred flag. Non-deferred Neon writes therefore sync inline under group mode; a sync-hook failure is after commit, not a rollback.,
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
        (R2.13: only volatile keys changed since its last write; the filter writes it within 250 ms)."""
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
        finally:
            self.depth, self.batch_high = 0, 0
            self.dirty.clear()
            self.rows_changed.clear()
            self.rows_deleted.clear()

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
    #   slice_labels=opc-basic,opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Delete one exact sid with indexed 64-rowid steps and rowid-only outer DELETEs, at most 2000 rows and a 2 ms work budget per committed batch; bounded deleted-event witnesses keep row-health debt exact until row_sets itself is forgotten, then the worker yields.,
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
        """
        if table not in FORGET_TABLES:
            raise ValueError('unsupported forget table')
        if self.depth:
            raise RuntimeError('forget requires its own Store.batch')
        limit = min(max(int(limit), 1), 2000)
        started, deleted = time.monotonic(), 0
        with self.batch():
            while deleted < limit:
                step = min(64, limit - deleted)
                if sid and table == 'events' and self._rows_counters is not None:
                    previous = self._rows_counters.states.get(sid)
                    if previous is not None:
                        removed = self.db.execute('SELECT seq FROM events WHERE rowid IN '
                            '(SELECT rowid FROM events WHERE sid=? LIMIT ?)', (sid, step)).fetchall()
                        self.rows_deleted[sid] = self.rows_deleted.get(sid, 0) + sum(r[0] > previous[1] for r in removed)
                changed = self.db.execute(f'DELETE FROM {table} WHERE rowid IN '
                    f'(SELECT rowid FROM {table} WHERE sid=? LIMIT ?)', (sid, step)).rowcount
                if sid and table in ('events', 'row_sets') and changed and not self.rows_in_file():
                    self.rows_changed.add(sid)
                deleted += changed
                if changed < step or time.monotonic() - started >= .002:
                    break
        return deleted, (time.monotonic() - started) * 1000

    def get(self, table, sid, key=None):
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
        return json.loads(row[0]) if row else None

    # @beacon[
    #   id=opc@Store.seed_agy_versions,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Seed indexed native versions once for pre-feed executions without rewriting their records or Claude tables; historical last-write times stay unknown until an execution is actually written.,
    # ]
    def seed_agy_versions(self):
        """Index pre-feed executions once; their historical last-write time is unknown, not now."""
        if self.db.execute("SELECT 1 FROM agy_meta WHERE key='seeded'").fetchone():
            return
        from .catalog.rules import socket_core
        version = self.agy_version()
        for sid, text in self.db.execute(
                "SELECT host_uuid, body FROM agy_records WHERE kind='execution' AND record_key='' ORDER BY host_uuid"):
            record = json.loads(text)
            version += 1
            self.db.execute('INSERT INTO agy_versions VALUES (?,?,?,?,?,?)',
                            (sid, version, None, record.get('program'), socket_core(record.get('socket')),
                             record.get('parent')))
        self.db.execute("UPDATE agy_meta SET value=? WHERE key='version'", (str(version),))
        self.db.execute("INSERT INTO agy_meta VALUES ('seeded','1')")

    def agy_version(self):
        """The Antigravity store's complete-through head, independent of native event cursors."""
        return int(self.db.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0])

    # @beacon[
    #   id=opc@Store.agy_put,
    #   slice_labels=opc-claude-seats,opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Write a Neon record and advance its backend-only owner version atomically, even for an unchanged body; execution writes also update indexed launch facts and last-write time. Uses an ordinary non-deferred Store.batch and its durability hook, without Claude session writes or Catalog hooks.,
    # ]
    def agy_put(self, kind, host_uuid, body, key=''):
        """One transaction for the record, version and selectors; events are not the change cursor."""
        if kind not in ('execution', 'receipt', 'control', 'hook', 'call', 'result',
                        'batch', 'source', 'native'):
            raise ValueError('unsupported Antigravity record kind')
        text = json.dumps(body, ensure_ascii=False)
        with self.batch():
            self.db.execute("UPDATE agy_meta SET value=CAST(value AS INTEGER)+1 WHERE key='version'")
            version = self.agy_version()
            self.db.execute('INSERT INTO agy_versions(host_uuid,version) VALUES (?,?) '
                            'ON CONFLICT(host_uuid) DO UPDATE SET version=excluded.version', (host_uuid, version))
            if kind == 'execution' and str(key) == '':
                from .catalog.rules import socket_core
                self.db.execute('UPDATE agy_versions SET updated_at=?, program=?, socket=?, parent=? WHERE host_uuid=?',
                                (time.time(), body.get('program'), socket_core(body.get('socket')),
                                 body.get('parent'), host_uuid))
            self.db.execute('INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)',
                            (kind, host_uuid, str(key), text))

    # @beacon[
    #   id=opc@Store.agy_changes,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Read one indexed page of changed native executions ordered by version and host UUID, honoring the caller's limit without another cap; while more rows remain the cursor is complete through the last returned version, otherwise through the store head.,
    # ]
    def agy_changes(self, since=0, limit=200):
        """The Catalog's complete-through semantics, in Antigravity's separate key space."""
        if type(since) is not int or since < 0:
            raise ValueError('since is a nonnegative Antigravity version')
        if type(limit) is not int or limit < 1:
            raise ValueError('limit is a positive integer')
        rows = self.db.execute(
            "SELECT r.body, v.version, v.updated_at FROM agy_versions AS v INDEXED BY agy_versions_by_version "
            "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
            'WHERE v.version>? ORDER BY v.version,v.host_uuid LIMIT ?', (since, limit + 1)).fetchall()
        more = len(rows) > limit
        entries = [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows[:limit]]
        return {'store': self.identity, 'version': entries[-1]['version'] if more else self.agy_version(),
                'has_more': more, 'rows': entries}

    # @beacon[
    #   id=opc@Store.agy_select,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Read native executions by indexed stored role or launch identity; program and parent compare verbatim, socket uses Catalog normalization, and role selection reads only execution metadata without transcript scans or an implicit cap.,
    # ]
    def agy_select(self, by, value):
        """Read indexed role or launch facts; role is stored authority, never a title or transcript inference."""
        from .catalog.rules import socket_core
        if by not in ('role', 'program', 'socket', 'parent', 'execution_id'):
            raise ValueError('select is by role, program, socket, parent or execution_id')
        if not isinstance(value, str):
            raise ValueError('select value is text')
        if by == 'role':
            rows = self.db.execute(
                "SELECT r.body, v.version, v.updated_at FROM agy_records AS r INDEXED BY agy_records_by_role "
                "JOIN agy_versions AS v ON v.host_uuid=r.host_uuid "
                "WHERE r.kind='execution' AND r.record_key='' AND json_extract(r.body,'$.role')=? "
                'ORDER BY r.host_uuid', (value,)).fetchall()
            return [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows]
        if by == 'execution_id':
            from .antigravity import host_id
            column, key = 'host_uuid', host_id(value)
        else:
            column, key = by, socket_core(value) if by == 'socket' else value
        index = '' if by == 'execution_id' else f' INDEXED BY agy_versions_by_{by}'
        rows = self.db.execute(
            f"SELECT r.body, v.version, v.updated_at FROM agy_versions AS v{index} "
            "CROSS JOIN agy_records AS r ON r.host_uuid=v.host_uuid AND r.kind='execution' AND r.record_key='' "
            f'WHERE v.{column}=? ORDER BY v.host_uuid', (key,)).fetchall()
        return [{'record': json.loads(row[0]), 'version': row[1], 'updated_at': row[2]} for row in rows]

    def agy_get(self, kind, host_uuid, key=''):
        row = self.db.execute('SELECT body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?',
                              (kind, host_uuid, str(key))).fetchone()
        return json.loads(row[0]) if row else None

    # @beacon[
    #   id=opc@Store.agy_records,
    #   slice_labels=opc-host-store,opc-neon-host,
    #   kind=ast,
    #   comment=Read and JSON-decode every matching Neon record in rowid order without paging; kind and optional owner constrain the query. Without host_uuid this walks the requested kind across executions; context_report requests one execution's retained native records before filtering its generation.,
    # ]
    def agy_records(self, kind, host_uuid=None):
        """Complete matching records or an explicit decode error; never a cropped inventory."""
        sql, args = 'SELECT body FROM agy_records WHERE kind=?', (kind,)
        if host_uuid is not None:
            sql += ' AND host_uuid=?'
            args += (host_uuid,)
        return [json.loads(row[0]) for row in self.db.execute(sql + ' ORDER BY rowid', args)]

    # @beacon[
    #   id=opc@Store.agy_event,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Append an independent Neon event with owner, generation and clock, then use the ordinary commit funnel; an enclosing batch owns its commit. These cursors never enter Claude events, row projection or the Claude forget table list.,
    # ]
    def agy_event(self, host_uuid, generation, kind, body=None, *, at=None):
        """Independent native cursors without feeding ACP frames to Claude's projector."""
        row = self.db.execute('INSERT INTO agy_events(host_uuid,generation,time,kind,body) VALUES (?,?,?,?,?)',
                              (host_uuid, generation, time.time() if at is None else at, kind,
                               json.dumps(body or {}, ensure_ascii=False)))
        self.commit()
        return row.lastrowid

    # @beacon[
    #   id=opc@Store.put,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=Write one keyed Claude operating record: batch session writes coalesce, session record hooks derive Catalog cards, and other journal writes derive agenda work in the same transaction. Commit outside a batch uses the same durability hook; cache and journal publication follow the committed outcome.,
    # ]
    def put(self, table, sid, body, key=None):
        if table == 'sessions' and self.depth:
            self.dirty[sid] = body  # written once, at the batch's commit
            return
        data = json.dumps(body, ensure_ascii=False)
        if table != 'sessions':
            written = self.db.execute(f'INSERT OR REPLACE INTO {table} VALUES (?,?,?)', (sid, key, data))
            if self.journal_hook is not None:
                self.journal_hook(table, sid, key, body, written.lastrowid)  # the agenda's entry, in this transaction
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
        return [json.loads(row[0]) for row in self.db.execute('SELECT body FROM receipts WHERE sid=?', (sid,))]

    def records(self, table, sid=None, where=None):
        """Every decoded body of one projection table (or of one sid). ``where`` is a fixed SQL condition written by
        the caller, never outside text: a background pass uses it so SQLite skips the rows it could never act on and
        only those it could are decoded on the host's one event loop."""
        if table not in ('incidents', 'recoveries', 'controls', 'quota_checks', 'observations', 'observer_recoveries'):
            raise ValueError('unsupported projection table')
        conditions, args = [], ()
        if sid is not None:
            conditions, args = ['sid=?'], (sid,)
        if where is not None:
            conditions.append(f'({where})')
        sql = f'SELECT body FROM {table}' + (' WHERE ' + ' AND '.join(conditions) if conditions else '')
        return [json.loads(row[0]) for row in self.db.execute(sql, args)]

    def incidents(self, cursor=None, sid=None, limit=100):
        # The ONE feed uses ordinary durable cursors and therefore composes with replay/raw.
        seq = self.parse_cursor(cursor)
        limit = min(max(int(limit), 1), 500)
        sql, args = "SELECT * FROM events WHERE seq>? AND kind='incident'", [seq]
        if sid is not None:
            sql, args = sql + ' AND sid=?', args + [sid]
        rows = self.db.execute(sql + ' ORDER BY seq LIMIT ?', (*args, limit + 1)).fetchall()
        items = [{**json.loads(row['detail']), 'cursor': self.cursor(row['seq'])} for row in rows[:limit]]
        return {'incidents': items, 'cursor': items[-1]['cursor'] if items else self.cursor(seq),
                'has_more': len(rows) > limit, 'gap': False}

    def permission(self, sid, generation, rid, body=None):
        if body is not None:
            self.db.execute('INSERT INTO permissions VALUES (?,?,?,?)',
                            (sid, generation, rid, json.dumps(body, ensure_ascii=False)))
            self.commit()
        row = self.db.execute('SELECT body FROM permissions WHERE sid=? AND generation=? AND rid=?',
                              (sid, generation, rid)).fetchone()
        if row is None and body is None:
            # The same native request ID redelivered after resume gets its original
            # decision, not a second permission mutation in a new generation.
            row = self.db.execute('SELECT body FROM permissions WHERE sid=? AND rid=? '
                                  'ORDER BY generation DESC LIMIT 1', (sid, rid)).fetchone()
        return json.loads(row[0]) if row else None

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
    #   comment=Append private generation stream bytes and return their offset; fsync the file before indexing unless the group raw hook takes ownership, and sync its directory once. Raw bodies live here, not in display-row structure.,
    # ]
    def append_bytes(self, sid, generation, stream, data):
        path = self.path(sid, generation, stream)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'ab') as f:
            offset = f.tell()
            f.write(data)
            f.flush()
            if self.raw_hook is None or not self.raw_hook(path, stream):
                os.fsync(f.fileno())  # the bytes and the file size, before any index row names them
        if path not in self.synced:
            # The file's directory entry needs one sync after the file appears; from then on the file's own fsync
            # makes each append durable.
            sync_directory(path.parent)
            self.synced.add(path)
        return offset

    # @beacon[
    #   id=opc@Store.event,
    #   slice_labels=opc-basic,opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Insert event metadata and raw byte coordinates, not frame bodies. Stream ends, task pointers, writer watermark and the optional inline row hook share the caller's batch; file mode projects separately. Commit publishes row debt, and rolled-back cursors are never reused.,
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
                if self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0] < self.seq_floor:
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
            self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                            ('stream_ends_through', str(cursor.lastrowid)))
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
        last = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
        if seq > last:
            raise ValueError('cursor ahead of durable log (gap)')
        return seq

    # @beacon[
    #   id=opc@Store.replay,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Read up to 500 event metadata records strictly after a store-identity cursor, optionally for one session. Global sequence gaps are allowed and the reply currently always reports gap false; raw bodies are fetched separately.,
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
            item['detail'] = json.loads(item['detail'])
            item['cursor'] = self.cursor(item.pop('seq'))
            result.append(item)
        return {'events': result, 'cursor': result[-1]['cursor'] if result else self.cursor(seq),
                'has_more': len(rows) > limit, 'gap': False}

    # @beacon[
    #   id=opc@Store.raw,
    #   slice_labels=opc-rows,opc-host-store,
    #   kind=ast,
    #   comment=Resolve one event cursor to an exact slice of its generation's raw file. Missing event coordinates refuse, missing files raise and short reads report ENODATA; no transcript or derived row substitutes for those bytes.,
    # ]
    def raw(self, cursor, start=0, length=1024*1024):
        seq = self.parse_cursor(cursor)
        row = self.db.execute('SELECT * FROM events WHERE seq=?', (seq,)).fetchone()
        if not row or not row['stream']:
            raise ValueError('event has no raw bytes')
        start, length = int(start), min(max(int(length), 1), 4*1024*1024)
        if start < 0 or start > row['length']:
            raise ValueError('raw slice outside event')
        with self.path(row['sid'], row['generation'], row['stream']).open('rb') as f:
            f.seek(row['offset'] + start)
            data = f.read(min(length, row['length'] - start))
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
    #   comment=Read-only whole-frame batch: one log-head query and one open per stream; at most 4 MiB and 1000 cursors per call, with remaining continuations and explicit skips for the ordinary raw fallback.,
    # ]
    def raw_frames(self, cursors, budget=4*1024*1024):
        """Read one bounded slice of requested frames, never a limit on the caller's history.

        `frames` maps served cursors to exact base64 bytes and total length. `remaining`
        preserves the unprocessed suffix (byte/cursor budget); `skipped` names cursors
        needing ordinary paged raw reads. No writes, transaction or intervening await.
        """
        if not isinstance(cursors, list):
            raise ValueError('cursors must be a list')
        budget = min(max(int(budget), 1), 4*1024*1024)
        last = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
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
                if not row or not row['stream']:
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
