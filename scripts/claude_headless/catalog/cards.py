"""The Catalog's writer in the core (contract rev 1 [ap:HHYXMF] §1, §2): one card per decodable session record.

A card is written by the store's ``record_hook`` inside the record's own transaction, at both record-write points
(``Store.batch``'s commit loop and the unbatched ``put('sessions')``), in a SAVEPOINT: if deriving or writing it fails,
the savepoint alone rolls back, the record still commits, and the session is remembered as stale and repaired by the
next background step. ``commit_hook(False)`` drops what the writer remembers for that transaction's sessions and
re-reads the change number, exactly as ``Store.batch`` drops its own cache.

Coalescing has no timer: a stage whose only difference from the last written card is ``recency`` (the column and the
body key) is deferred, and written by that session's next other change or by the first stage arriving 1.0 s or more
(the host's own monotonic clock) after its last card write. A stage that changes nothing writes nothing.

The live fields ``Host.state`` adds ride on the card (§2): ``resident`` (the core holds the session's owner),
``settled_at`` (wall clock, from the monotonic ``settled_since``, anchored once at attach so an age read back equals
``monotonic() - settled_since``), ``collecting`` and ``attention``. ``touch(sid)`` writes them when they change with no
record write, committed by the end of the core step that made the change (line B leg 5, DECISION [ap:QEPPTB] term 1:
a read the Reader's door hands off after that step sees it, with no flush at the hand-off): inside an open batch at
once, into its transaction (committed when the batch closes, in that same step); otherwise at once, in one small
commit. They are one core's memory:
catalog_meta lists the cards carrying one (``LIVELY``, kept in each card write's transaction), and the next core's
attach clears exactly those before it adopts anything, so a restarted host never answers its predecessor's fields.

A store's first build, a repair after an older writer, and a rules-version restage run in background steps (B6: 12 ms of
work and its commit's sync inline, about 28 ms; 6 ms and the log write under group sync, about 10 ms), never on the
start-up path; until every record has its card the host does not announce ``catalog`` or
``questions`` and v1 answers from the old path ([ap:BQKQDF] items 6, 24). A step owns its transaction, and its progress
is commit-scoped: a pass's position, a finished pass leaving the queue and a repaired stale card's marker become the
Catalog's only once the step's commit returns, so a step that fails anywhere, its commit included, leaves all three as
they were and every card it wrote is written again ([ap:NJTCZZ] item 1). That holds in both sync modes: the step commits
on the core's own connection, and only an error raised there rolls it back.
"""
import asyncio
import collections
import hashlib
import json
import math
import time

from . import rules, schema
from ..card_writer import claude_card

CARD_FORMAT = 5
"""This module's derivation of the columns and body: bumped with any change, beside ``rules.RULES_VERSION`` (2: the
cards carrying live fields are listed in catalog_meta; 3: the body carries card1;
4: card1 carries generation release checklists, including previous generations, so pre-activation cards restage once;
5: card1 carries public account, display and bounded <= 512 B context from the durable last_completed_model_call, so
pre-activation Claude cards restage once)."""
LIVELY = 'lively'
"""catalog_meta's key for the sids whose card carries a live field: one core's memory, cleared when the next attaches."""
DERIVATION = f'{rules.RULES_VERSION}.{CARD_FORMAT}'
COALESCE_SECONDS = 1.0
STEP_SECONDS = 0.012      # one background step's work budget inline (its commit adds a sync); B6 allows 50 ms
STEP_SECONDS_GROUP = 0.006  # under group sync (its commit writes the log only, and a smaller one stalls less; 128(1))
STEP_ROWS = 64            # session rows read per fetch inside a step
INLINE_CHECK = 2000       # at attach, rows written since the last pass are checked inline up to this many
MEMORY = 1024             # last-written card signatures kept; a miss reads the card row back
_INT64 = (-(1 << 63), (1 << 63) - 1)
_REAL = ('created', 'recency', 'archived_at', 'settled_at', 'quota_at')
LIVE = ('resident', 'settled_at', 'collecting', 'attention')
DERIVED = tuple(column for column in schema.COLUMNS if column not in ('sid', 'version', 'record_rowid', 'card'))


def _text(value):
    return value if isinstance(value, str) else None


def _int(value):
    return value if type(value) is int and _INT64[0] <= value <= _INT64[1] else None


def _real(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return None if math.isnan(value) else value


def _cursor_seq(cursor):
    """oc_backend.cursor_seq's reading of a frame cursor (its sequence, -1 when unreadable), clamped to SQLite."""
    try:
        seq = int(str(cursor).rsplit(':', 1)[1])
    except (IndexError, ValueError):
        return -1
    return min(max(seq, _INT64[0]), _INT64[1])


def current_model(record):
    """The model the session runs now: its applied model, else its effective controls', else its last call's."""
    controls = record.get('controls_effective') if isinstance(record.get('controls_effective'), dict) else {}
    call = record.get('last_completed_model_call') if isinstance(record.get('last_completed_model_call'), dict) else {}
    for name in (record.get('actual_model'), controls.get('model'), call.get('model')):
        if isinstance(name, str) and name.strip():
            return name
    return None


def model_window(record):
    """(rules.model_key of the current model, its measured context window or None)."""
    name = current_model(record)
    key = rules.model_key(name)
    windows = record.get('context_windows')
    if key is None or not isinstance(windows, dict):
        return key, None
    window = windows.get(name)
    if not (type(window) is int and window > 0):
        window = next((value for found, value in windows.items()
                       if rules.model_key(found) == key and type(value) is int and value > 0), None)
    return key, _int(window)


def quota_columns(record, group):
    """(quota_at, quota_seq, quota_ok) for a record in a quota group. A frame is a finite ``quota_at``; a frameless
    annual candidate, or a frame whose time no lane can read, sorts last at -inf (never a frame for the annual lane;
    the stored lane's own -inf key). ``quota_ok``: the frame's account and generation are the record's own."""
    if group is None:
        return None, None, None
    info, at = record.get('last_rate_limit_info'), record.get('last_rate_limit_at')
    framed = isinstance(info, dict) and bool(info)
    binding = record.get('credential_binding')
    if isinstance(binding, dict) and binding.get('mode') == 'annual_oauth':
        quota_at = float(at) if framed and type(at) in (int, float) and math.isfinite(at) else -math.inf
    else:
        quota_at = _real(at)  # the stored lane's key: any number counts, else -inf
        quota_at = -math.inf if quota_at is None else quota_at
    generation = record.get('last_rate_limit_generation')
    ok = (record.get('last_rate_limit_account') == record.get('account') and type(generation) is int
          and generation == record.get('generation'))
    return quota_at, _cursor_seq(record.get('last_rate_limit_cursor')), int(ok)


archived_at = rules.archived_ms  # the tombstone's archive time in ms as the window reads it: one copy, in rules


def derive(record, live):
    """(columns, body) of one decodable record: ``columns`` maps every DERIVED column to its value (REAL columns as
    floats, so a card read back compares equal), ``body`` is ``rules.card_of``'s dict plus the one writer's ``card1``."""
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    archived = record.get('archived')
    try:
        settled = 1 if rules.start_settled(record) else 0
    except NotImplementedError:
        settled = 0  # line E's rule is a stub: 0 means "walk it" ([ap:BQKQDF] item 6)
    model, window = model_window(record)
    group = rules.quota_group(record)
    quota_at, quota_seq, quota_ok = quota_columns(record, group)
    resident, settled_at, collecting, attention = live
    body = rules.card_of(record)
    body['card1'] = claude_card(record, live=live)
    columns = {
        'phase': 'tombstone' if archived else 'live' if rules.is_live(record) else 'finished',
        'busy': int(rules.is_busy(record)), 'kept': int(rules.is_kept(record)), 'settled': settled,
        'forget_pending': int(bool(record.get('forget_pending'))), 'resident': resident,
        'fault': int(rules.has_fault(record)), 'role': _text(record.get('role')), 'program': rules.program_of(record),
        'socket': rules.socket_core(record.get('socket')), 'parent': _text(record.get('parent')),
        'launched_by': _text(labels.get('launched_by')), 'title': _text(labels.get('title')),
        'state': _text(record.get('state')), 'owner': _text(record.get('owner')),
        'generation': _int(record.get('generation')), 'model': model, 'window': window,
        'created': _real(body['created']), 'recency': _real(body['recency']), 'archived_at': archived_at(archived),
        'settled_at': settled_at, 'collecting': collecting, 'attention': attention, 'quota_group': group,
        'quota_at': quota_at, 'quota_seq': quota_seq, 'quota_ok': quota_ok}
    return columns, body


def signature(columns, body):
    """What the coalescing rule compares: every derived column and body key but ``recency``."""
    data = [{k: v for k, v in columns.items() if k != 'recency'}, {k: v for k, v in body.items() if k != 'recency'}]
    return hashlib.blake2b(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode(),
                           digest_size=16).digest()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


_UPSERT = (f"INSERT INTO cards ({', '.join(schema.COLUMNS)}) VALUES ({', '.join('?' * len(schema.COLUMNS))}) "
           f"ON CONFLICT(sid) DO UPDATE SET "
           + ', '.join(f'{c}=excluded.{c}' for c in schema.COLUMNS if c != 'sid'))


# @beacon[
#   id=opc@Cards,
#   slice_labels=opc-host-core,
#   kind=ast,
#   comment=Owns committed indexed Claude cards, record-transaction hooks using the actual session row ID and live-field touches; repairs and first builds run cooperatively while Reader queries reuse the same answer code on read-only connections.,
# ]
class Cards:
    """The Catalog attached to one core: its hooks, its touch lines' target and its background build."""

    def __init__(self, host):
        self.host, self.store, self.db = host, host.store, host.store.db
        self.memory = collections.OrderedDict()   # sid -> (signature, recency, written at): written, committed
        self.txn = {}                             # sid -> that entry, or None: written in the open store transaction
        self.pending = set()                      # touched outside a batch, not yet written
        self.flush_scheduled = False
        self.stale = {}                           # sid -> failure type: derived work that failed, to repair
        self.deferred = 0                         # stages deferred by coalescing (health)
        self.failures = collections.Counter()
        self.work = collections.deque()           # background passes: dicts with kind, position, through, force
        self.wake = None
        self.anchor_wall, self.anchor_mono = host.supervisor.clock(), host.monotonic()
        if self.db.in_transaction:
            self.db.commit()  # never at attach in practice: the store commits its own migrations before
        created = schema.ensure(self.db)
        if schema.meta_get(self.db, 'version') is None:
            schema.meta_set(self.db, 'version', 0)
        if schema.meta_get(self.db, 'reader') is None:
            schema.meta_set(self.db, 'reader', 'off')
        collector = getattr(host, 'collector', None)
        if collector is not None:
            from session_card import CLASSES
            thresholds = {cls: collector.grace_for(cls) for cls in CLASSES}
        else:
            thresholds = getattr(host, 'collection_threshold', 10800)
        schema.meta_set(self.db, 'collection_threshold', json.dumps(thresholds))
        epoch = self.db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()
        epoch = '0' if epoch is None or epoch[0] is None else str(epoch[0])
        if (schema.meta_get(self.db, 'store_epoch') or '0') != epoch:
            schema.new_store(self.db)  # the store's epoch moved (a machine crash, R2): every follower resyncs once
        schema.meta_set(self.db, 'store_epoch', epoch)
        schema.meta_set(self.db, 'clock_anchor', json.dumps([self.anchor_wall, self.anchor_mono]))
        self.version = int(schema.meta_get(self.db, 'version'))
        self.lively = set()
        self.unlive()
        self.ready = self.plan_start(created)
        self.store.commit()  # it may carry a new store token: a commit whose loss would matter (item 77)
        self.store.record_hook, self.store.commit_hook = self.record_hook, self.commit_hook
        host.health_parts.append(self.health)
        host.serve_parts.append(_Runner(self))

    # ---------------------------------------------------------------------------------------------- start-up plan

    def unlive(self):
        """Clear the live fields an earlier core left on its cards. They were that core's memory (whom it held, its
        settled clocks, its collection checks, its supervisor's attention); this core holds nothing yet, and what it
        adopts it restages. Bounded by what that core held (catalog_meta's list), never a scan."""
        stored = schema.meta_get(self.db, LIVELY)
        for sid in json.loads(stored) if stored else []:
            self.version += 1
            self.db.execute('UPDATE cards SET resident=0, settled_at=NULL, collecting=0, attention=NULL, version=? '
                            'WHERE sid=?', (self.version, sid))
        self.db.execute("UPDATE catalog_meta SET value=? WHERE key='version'", (str(self.version),))
        schema.meta_set(self.db, LIVELY, '[]')

    def track(self, sid, live):
        """Keep catalog_meta's list of cards carrying a live field current, inside the open transaction."""
        lively = tuple(live) != (0, None, 0, None)
        if lively == (sid in self.lively):
            return
        changed = self.lively | {sid} if lively else self.lively - {sid}
        schema.meta_set(self.db, LIVELY, json.dumps(sorted(changed)))
        self.lively = changed  # only once written: a failed write leaves the list as committed

    def reload(self):
        """After a rolled-back transaction: the change number and the live list as committed."""
        self.version = int(schema.meta_get(self.db, 'version'))
        self.lively = set(json.loads(schema.meta_get(self.db, LIVELY) or '[]'))

    def migration_stamp(self):
        row = self.db.execute("SELECT value FROM meta WHERE key='migration_unit2'").fetchone()
        return row[0] if row else None

    def plan_start(self, created):
        """Queue what this start owes and answer readiness, with bounded reads only: never a build on the start-up
        path. A first build covers every record; after an older writer, only rows written since the last pass
        (``repaired_through``: INSERT OR REPLACE always takes a new, higher rowid) are checked, by rowid range.
        A rules or derivation change, or ``Store.migrate`` rewriting records in place (it keeps their rowids),
        restages every card in the background while the cards still answer."""
        through = self.db.execute('SELECT COALESCE(MAX(rowid), 0) FROM sessions').fetchone()[0]
        watermark = schema.meta_get(self.db, 'repaired_through')
        if created or watermark is None:
            if through:
                self.work.append({'kind': 'build', 'position': 0, 'through': through, 'force': False})
                return False
            self.finish({'kind': 'build', 'through': 0})  # nothing to build: complete at once, committed by attach
            return True
        watermark, ready = int(watermark), True
        changed = self.db.execute('SELECT count(*) FROM sessions WHERE rowid > ?', (watermark,)).fetchone()[0]
        if changed and (changed > INLINE_CHECK or self.db.execute(
                'SELECT 1 FROM sessions s LEFT JOIN cards c ON c.sid = s.sid WHERE s.rowid > ? '
                'AND (c.sid IS NULL OR c.record_rowid != s.rowid) LIMIT 1', (watermark,)).fetchone()):
            ready = False  # another writer touched records: repair them before answering from cards
            self.work.append({'kind': 'repair', 'position': watermark, 'through': through, 'force': False})
        elif changed:
            schema.meta_set(self.db, 'repaired_through', through)
        target = schema.meta_get(self.db, 'restage_target')
        if (schema.meta_get(self.db, 'rules_version') != DERIVATION or target is not None
                or schema.meta_get(self.db, 'migration_unit2_seen') != self.migration_stamp()):
            position = schema.meta_get(self.db, 'restage_through') if target == DERIVATION else None
            self.work.append({'kind': 'restage', 'position': int(position or 0), 'through': through, 'force': True})
            schema.meta_set(self.db, 'restage_target', DERIVATION)
        return ready

    # ----------------------------------------------------------------------------------------------- the hooks

    def live_of(self, sid):
        """The card's live fields now: (resident, settled_at, collecting, attention)."""
        session = self.host.sessions.get(sid)
        if session is None:
            resident, settled_at, collecting = 0, None, 0
        else:
            since = session.settled_since
            resident, collecting = 1, int(bool(session.collection_in_progress))
            settled_at = None if since is None else _real(self.anchor_wall + (since - self.anchor_mono))
        entries = self.host.supervisor.attention_for(sid)
        return resident, settled_at, collecting, (dumps(entries) if entries else None)

    def record_hook(self, sid, record, text):
        """Stage the actual session row's card inside its transaction, including an UPSERT that inserted no row.

        Another table may own last_insert_rowid(); the session primary key identifies this hook's row.
        The existing SAVEPOINT and failure publication remain unchanged; never raise.
        """
        try:
            self.db.execute('SAVEPOINT catalog_card')
        except Exception as error:
            self.failed(sid, error)
            return
        try:
            rowid = self.db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()[0]
            self.stage_record(sid, record, rowid)
        except Exception as error:
            try:
                self.db.execute('ROLLBACK TO catalog_card')
            except Exception:
                pass
            self.txn[sid] = None
            self.failed(sid, error)
        finally:
            try:
                self.db.execute('RELEASE catalog_card')
            except Exception:
                pass

    def commit_hook(self, committed):
        """After the store's commit (True) or its failure/rollback (False)."""
        if committed:
            for sid, entry in self.txn.items():
                if entry is None:
                    self.memory.pop(sid, None)
                else:
                    self.remember(sid, entry)
            self.txn.clear()
            return
        touched, self.txn = set(self.txn), {}
        for sid in touched:
            self.memory.pop(sid, None)
        try:
            self.reload()
        except Exception:
            pass  # read again at the next card write's failure; never raise into the store
        if touched:
            self.pending.update(touched)  # a live field may have moved inside the failed step
            self.schedule_flush()

    def failed(self, sid, error):
        self.stale[sid] = type(error).__name__
        self.failures[type(error).__name__] += 1
        self.ready = False
        self.kick()

    def remember(self, sid, entry):
        self.memory[sid] = entry
        self.memory.move_to_end(sid)
        while len(self.memory) > MEMORY:
            self.memory.popitem(last=False)

    def last_written(self, sid):
        """(signature, recency, written at) of the card as written, from memory or read back (written at unknown)."""
        if sid in self.txn:
            return self.txn[sid]
        if sid in self.memory:
            self.memory.move_to_end(sid)
            return self.memory[sid]
        row = self.db.execute(f"SELECT {', '.join(DERIVED)}, card FROM cards WHERE sid=?", (sid,)).fetchone()
        if row is None:
            return None
        columns = dict(zip(DERIVED, row[:-1]))
        return signature(columns, json.loads(row[-1])), columns['recency'], -math.inf

    def stage_record(self, sid, record, rowid, *, force=False):
        """Derive and, unless coalescing or no change says otherwise, write one record's card (open transaction).
        Coalescing and the no-change skip are for live records only (§2's streaming sessions): a record that is not
        live always writes its card, so ``version`` moves at every write of a finished record and ``changes`` names
        it ([ap:BQKQDF] 97(1): the App's mirror follows ``changes`` to keep finished rows exact)."""
        columns, body = derive(record, self.live_of(sid))
        self.pending.discard(sid)
        now = self.host.monotonic()
        mark = signature(columns, body)
        if not force and columns['phase'] == 'live':
            last = self.last_written(sid)
            if last is not None and last[0] == mark:
                deferred = last[1] != columns['recency']
                if not deferred or now - last[2] < COALESCE_SECONDS:
                    # Nothing a reader sees changed, or activity only (written by the next other change or a stage
                    # 1 s on). The record still took a new rowid: the card follows it, with no version, so that a
                    # card behind its record means another writer only (line E, [ap:BQKQDF] 95).
                    self.db.execute('UPDATE cards SET record_rowid=? WHERE sid=? AND record_rowid IS NOT ?',
                                    (rowid, sid, rowid))
                    self.deferred += deferred
                    return False
        self.write(sid, rowid, columns, body)
        self.txn[sid] = (mark, columns['recency'], now)
        return True

    def write(self, sid, rowid, columns, body):
        self.version += 1
        values = {'sid': sid, 'version': self.version, 'record_rowid': rowid, **columns, 'card': dumps(body)}
        self.db.execute(_UPSERT, [values[column] for column in schema.COLUMNS])
        self.db.execute("UPDATE catalog_meta SET value=? WHERE key='version'", (str(self.version),))
        self.track(sid, [columns[column] for column in LIVE])

    def stage(self, sid, record):
        """``catalog.stage``: the card of a record already written, outside the store's hooks (its own commit when no
        transaction is open; inside the open one otherwise)."""
        row = self.db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()
        if row is None:
            return False
        owned = not self.db.in_transaction
        if owned:
            self.db.execute('BEGIN')
        try:
            written = self.stage_record(sid, record, row[0])
            if owned:
                self.db.commit()
                self.commit_hook(True)
        except Exception as error:
            if owned:
                self.db.rollback()
                self.commit_hook(False)
            self.failed(sid, error)
            return False
        return written

    # ---------------------------------------------------------------------------------------------- readers

    def context(self):
        """This core's clocks and cursor scope for an answer (the Reader reads the same from catalog_meta)."""
        return {'now': self.host.supervisor.clock(), 'cursor_scope': self.host.list_cursor_scope,
                'settled_now': self.anchor_wall + (self.host.monotonic() - self.anchor_mono)}

    def answer(self, method, params):
        """A Reader verb answered in the core from the cards (the Reader off, §6): v1 ``list``, ``state``,
        ``program_activity`` or one of the six questions. Pending touches are written first."""
        from . import questions, v1
        self.flush()
        context = self.context()
        if method == 'list':
            return v1.list_v1(self.db, params, **context)
        if method == 'state':
            return v1.state_v1(self.db, params, **context)
        if method == 'program_activity':
            return v1.program_activity_v1(self.db, params, **context)
        return questions.ASK[method](v1.Context(self.db, **context), **params)

    # ----------------------------------------------------------------------------------------------- touches

    def touch(self, sid):
        """A live field (resident, settled_at, collecting, attention) changed with no record write in this step:
        committed by the end of this core step (DECISION [ap:QEPPTB] term 1), so a read the Reader's door hands off
        after it sees it with no flush. Inside an open batch it is written into the batch's transaction, committed when
        the batch closes in this same step (production never awaits inside one); otherwise written and committed now,
        in one small transaction (a touch that changes nothing writes nothing). Only a connection busy with another
        transaction (never at a touch in practice) leaves it pending for the next step's flush."""
        if self.store.depth:
            self.write_live(sid)  # into the open batch's transaction: no commit of its own
        else:
            self.pending.add(sid)
            self.flush()
            if self.pending:
                self.schedule_flush()

    def write_live(self, sid):
        live = self.live_of(sid)
        row = self.db.execute('SELECT resident, settled_at, collecting, attention FROM cards WHERE sid=?',
                              (sid,)).fetchone()
        if row is None or tuple(row) == live:
            return False
        self.db.execute('SAVEPOINT catalog_touch')
        try:
            self.version += 1
            self.db.execute('UPDATE cards SET resident=?, settled_at=?, collecting=?, attention=?, version=? '
                            'WHERE sid=?', (*live, self.version, sid))
            self.db.execute("UPDATE catalog_meta SET value=? WHERE key='version'", (str(self.version),))
            self.track(sid, live)
        except Exception:
            self.db.execute('ROLLBACK TO catalog_touch')
            raise
        finally:
            self.db.execute('RELEASE catalog_touch')
        self.memory.pop(sid, None)
        if self.store.depth:
            self.txn.setdefault(sid, None)
        return True

    def schedule_flush(self):
        if self.flush_scheduled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.flush()
            return
        self.flush_scheduled = True
        loop.call_soon(self.flush)

    def flush(self):
        """Write every pending touch in one small commit, when the store's connection is free."""
        self.flush_scheduled = False
        if not self.pending or self.store.depth or self.db.in_transaction:
            return
        sids, self.pending = sorted(self.pending), set()
        try:
            self.db.execute('BEGIN')  # one transaction: each touch's savepoint nests in it, one commit for all
            for sid in sids:
                self.write_live(sid)
            self.db.commit()
        except Exception as error:
            try:
                self.db.rollback()
            except Exception:
                pass
            self.reload()
            for sid in sids:
                self.memory.pop(sid, None)
                self.failed(sid, error)

    # --------------------------------------------------------------------------------------- background passes

    def kick(self):
        if self.wake is not None:
            self.wake.set()

    def has_work(self):
        return bool(self.work or self.stale or self.pending)

    def step_budget(self):
        """Use ``STEP_SECONDS_GROUP`` with an attached group Syncer ([ap:BQKQDF] 128(1)).
        Explicit startup inline mode attaches no Syncer and uses ``STEP_SECONDS``:
        each commit synchronizes, so its work steps are fewer and larger."""
        syncer = getattr(self.host, 'syncer', None)
        return STEP_SECONDS_GROUP if syncer is not None else STEP_SECONDS

    # @beacon[
    #   id=opc@Cards.step,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Builds or repairs one cooperative card slice with a 12 ms inline or 6 ms group-mode work target; progress and readiness advance only after commit, whose latency is not preempted by that target.,
    # ]
    def step(self, budget=None):
        """One bounded slice of owed work on the core's thread (``budget`` seconds of work, else
        :meth:`step_budget`'s); never while the store's transaction is open.

        The step owns its transaction, and what it did becomes the Catalog's only once that transaction commits: the
        stale markers it repaired are retired, its pass moves to the position reached, and a finished pass leaves the
        queue, all after ``commit`` returns. Any failure (a row, a finished pass's facts, the commit itself) rolls the
        transaction back and leaves the queue, every position and the stale set exactly as they were, so the next step
        writes again every card that rolled back, and readiness, ``repaired_through`` and a restart never vouch for a
        card that is not there ([ap:NJTCZZ] item 1)."""
        if self.store.depth or self.db.in_transaction:
            return False
        budget = self.step_budget() if budget is None else budget
        started = time.monotonic()
        self.flush()
        repaired, current, reached = (), None, None
        try:
            if self.stale:
                repaired = self.repair_stale(started, budget)
            elif self.work:
                current = self.work[0]
                reached = self.advance(current, started, budget)
            if self.db.in_transaction:
                self.db.commit()
        except BaseException as error:
            try:
                self.db.rollback()
            except Exception:
                pass
            self.reload()
            self.memory.clear()
            if not isinstance(error, Exception):
                raise  # an interrupt: rolled back like any failure, then on its way
            self.failures[type(error).__name__] += 1
            return False
        for sid in repaired:
            self.stale.pop(sid, None)
        if current is not None:
            current['position'], finished = reached
            if finished and self.work and self.work[0] is current:
                self.work.popleft()
        self.ready = not self.stale and not any(work['kind'] in ('build', 'repair') for work in self.work)
        return True

    def restage_row(self, rowid, sid, raw):
        from ..store import Store
        try:
            record = Store.decode_session(raw)
        except (ValueError, TypeError, RecursionError):
            self.db.execute('DELETE FROM cards WHERE sid=?', (sid,))  # undecodable: lists omit it, so has no card
            self.track(sid, (0, None, 0, None))
            self.memory.pop(sid, None)
            return
        columns, body = derive(record, self.live_of(sid))
        self.write(sid, rowid, columns, body)
        self.remember(sid, (signature(columns, body), columns['recency'], self.host.monotonic()))

    def repair_stale(self, started, budget):
        """Restage stale cards from their records in the step's open transaction (a record that is gone loses its
        card), oldest marker first, as many as the budget allows. Answers the sids repaired: :meth:`step` retires
        their markers only once that transaction commits, so a rolled-back repair is repaired again."""
        repaired = []
        for sid in list(self.stale):
            row = self.db.execute('SELECT rowid, CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()
            if row is None:
                self.db.execute('DELETE FROM cards WHERE sid=?', (sid,))
                self.track(sid, (0, None, 0, None))
            else:
                self.restage_row(row[0], sid, row[1])
            repaired.append(sid)
            if time.monotonic() - started > budget:
                break
        return repaired

    def advance(self, work, started, budget):
        """One step of a pass over the rows in ``(position, through]``: each row whose card is missing or behind its
        record (every row, when forced) restaged in the step's open transaction, with a restage's resume point
        (``restage_through``) and a finished pass's facts (:meth:`finish`) written in that same transaction. Answers
        ``(position reached, finished)`` and leaves ``work`` as it was: :meth:`step` moves the pass, or retires it, only
        once that transaction commits."""
        position = work['position']
        while time.monotonic() - started <= budget:
            rows = self.db.execute(
                'SELECT s.rowid, s.sid, CAST(s.record AS BLOB), c.record_rowid FROM sessions s '
                'LEFT JOIN cards c ON c.sid = s.sid WHERE s.rowid > ? AND s.rowid <= ? ORDER BY s.rowid LIMIT ?',
                (position, work['through'], STEP_ROWS)).fetchall()
            for rowid, sid, raw, card_rowid in rows:
                if work['force'] or card_rowid != rowid:
                    self.restage_row(rowid, sid, raw)
                position = rowid
                if time.monotonic() - started > budget:
                    break
            if work['kind'] == 'restage':
                schema.meta_set(self.db, 'restage_through', position)
            if len(rows) < STEP_ROWS and (not rows or position >= rows[-1][0]):
                self.finish(work)
                return position, True
        return position, False

    def finish(self, work):
        """A finished pass's facts, in the open transaction: a build's or repair's ``repaired_through``, a build's or
        restage's derivation stamp. A queued pass leaves the queue only once they commit (:meth:`step`)."""
        if work['kind'] in ('build', 'repair'):
            schema.meta_set(self.db, 'repaired_through', work['through'])
        if work['kind'] in ('build', 'restage'):
            schema.meta_set(self.db, 'rules_version', DERIVATION)
            schema.meta_set(self.db, 'migration_unit2_seen', self.migration_stamp())
            self.db.execute("DELETE FROM catalog_meta WHERE key IN ('restage_through', 'restage_target')")

    def run_pending(self, budget=None):
        """Every owed step now (tests and tools; the host runs them in the background)."""
        while self.has_work() and self.step(budget):
            pass
        return self.ready

    def rebuild(self, all=False):
        """Queue a repair of the cards an older writer left missing or stale (``all``: restage every card, with a
        new store token so every follower resyncs)."""
        through = self.db.execute('SELECT COALESCE(MAX(rowid), 0) FROM sessions').fetchone()[0]
        if all:
            schema.new_store(self.db)
            self.work.append({'kind': 'restage', 'position': 0, 'through': through, 'force': True})
            schema.meta_set(self.db, 'restage_target', DERIVATION)
        else:
            position = int(schema.meta_get(self.db, 'repaired_through') or 0)
            self.work.append({'kind': 'repair', 'position': position, 'through': through, 'force': False})
            self.ready = False
        if self.db.in_transaction:
            self.store.commit()  # a new store token when ``all``: through the store's own commit (item 77)
        self.kick()

    # ----------------------------------------------------------------------------------------------- health

    def health(self):
        """The Catalog's health part: ``catalog`` and ``questions`` once every record has its card, line C1's launch
        preconditions beside them ([ap:BQKQDF] item 52), and the build's own state."""
        facts = {'catalog_state': {'ready': self.ready, 'version': self.version, 'stale': len(self.stale),
                                   'deferred': self.deferred, 'failures': dict(self.failures),
                                   'work': [{k: work[k] for k in ('kind', 'position', 'through')}
                                            for work in self.work]}}
        if self.ready:
            facts.update(catalog=1, questions=1)
        try:
            from . import launch
        except ImportError:
            launch = None
        try:
            facts.update(getattr(launch, 'health', lambda host: {})(self.host) or {})
        except Exception as error:
            facts['catalog_state']['launch_health_error'] = type(error).__name__
        return facts

    def serving(self):
        """Whether v1 and the questions answer from cards now: every record has its current card and no batch is
        open on the core (a test can await inside one; production never does, and the old path is its oracle)."""
        return self.ready and not self.store.depth

    def start_basis(self):
        """What the cards can answer for at a start (line E's start by index, [ap:BQKQDF] 95, 99(4)(b), 114(1)).

        None while no card can be trusted: a first build is pending, or a restage that is not a derivation change (a
        forced ``rebuild(all=True)``, another host's unfinished restage, or records ``Store.migrate`` rewrote in place,
        which keep their rowids). Otherwise ``(restaging_from, doubts)``: ``restaging_from`` is None when no restage is
        owed, else the derivation every card not yet restaged was completed under (``rules_version``), against which
        line E's own stamp says whether ``rules.start_settled`` changed with it; ``doubts`` are the sids in a pending
        repair's range whose card is missing or behind its record, and every stale card. Read-only, bounded by what was
        written since the last verified pass (a restage's range is never read)."""
        kinds = {work['kind'] for work in self.work}
        if 'build' in kinds:
            return None
        restaging_from = None
        if 'restage' in kinds:
            restaging_from = schema.meta_get(self.db, 'rules_version')
            if (restaging_from in (None, DERIVATION)
                    or schema.meta_get(self.db, 'migration_unit2_seen') != self.migration_stamp()):
                return None
        sids = set(self.stale)
        for work in self.work:
            if work['kind'] == 'repair':
                sids.update(sid for (sid,) in self.db.execute(
                    'SELECT s.sid FROM sessions s LEFT JOIN cards c ON c.sid = s.sid WHERE s.rowid > ? '
                    'AND s.rowid <= ? AND (c.sid IS NULL OR c.record_rowid != s.rowid)',
                    (work['position'], work['through'])))
        return restaging_from, sorted(sids)

    def unverified(self):
        """The records a start cannot judge from their cards (line E's start by index, [ap:BQKQDF] 95): None while a
        first build or a restage is pending (every card is in question); otherwise the sids in a pending repair's
        range whose card is missing or behind its record, exactly what that repair will restage (empty when the
        Catalog serves): :meth:`start_basis`'s doubts when no build or restage is owed."""
        if any(work['kind'] in ('build', 'restage') for work in self.work):
            return None
        return self.start_basis()[1]


class _Runner:
    """The serve part that runs the Catalog's owed work in the background, one bounded step per event-loop turn."""

    def __init__(self, cards):
        self.cards, self.task = cards, None

    async def start(self):
        self.cards.wake = asyncio.Event()
        self.task = asyncio.create_task(self.run())

    async def run(self):
        cards = self.cards
        while True:
            if cards.has_work():
                if not cards.step():
                    await asyncio.sleep(0.05)  # the store's transaction is open or a step failed: try again shortly
                    continue
                await asyncio.sleep(0)
            else:
                cards.wake.clear()
                await cards.wake.wait()

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
