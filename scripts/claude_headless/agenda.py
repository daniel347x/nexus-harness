"""The agenda (contract rev 1 [ap:HHYXMF] §9; line E): what the clock owes, so no clock pass reads history.

Table ``agenda(kind, sid, rid, due_at, PRIMARY KEY(kind, sid, rid))`` with ``(due_at)``: one entry per journal row
that still owes the clock (or a start) something, derived from that row's body by one pure function,
:func:`derive`, and written where the row is written, in the row's own transaction. An entry never carries evidence:
``due_at`` is when a clock pass next owes the row a look (``NULL``: open, but no clock pass's: a start walks its
session). The kinds, each from its journal table:

- ``recovery`` (``recoveries``): every recovery not completed, blocked or cancelled. A scheduled one is due at once
  and on every tick while scheduled (``Supervisor.consider_recovery`` acts on it whatever its ``due_at``, as
  today); a claimed or accepted one has ``NULL``: the start walks its session, which settles it.
- ``quota_episode`` (``quota_checks``): an episode ``QuotaWake.tick`` could act on: not sent, with a deadline (due at
  the later of ``due_at`` and ``next_attempt_at``); or stopped by the operator after a Send may have been admitted
  (``submission`` retained) and not yet seen delivered, reconciled every tick as today.
- ``observer_publish`` (``observer_recoveries``): publication enabled and not confirmed, due 30 s after its last
  attempt (``Host.publish_observer_reports``' own retry cadence).
- ``notice`` (``observer_recoveries``): a Conductor notice still due or sending, due at its earliest
  ``next_attempt_at`` (``ConductorNotices.tick``).
- ``watch`` (``watch_coverage``): a registration armed, checking or starting: due on every coverage observation, and
  what a start's walk must reach (``Host.unsettled_at_start``'s ``watched``).
- ``retirement`` (``observations``, [ap:BQKQDF] 95): an observer owner's retirement in flight (``RETIREMENT_PHASES``),
  ``NULL``: owed to the start (``ObservationLedger.recover_frozen_retirements``), never to a clock pass. Its rows are
  read for ``$.retirement.phase`` alone, never decoded whole.
- ``transition`` (``observer_recoveries``, [ap:BQKQDF] 128(2)): an operation row whose transition may still be
  physically pending (the static half of ``restart_state.physical_pending``), or that it could not read; ``NULL``:
  owed to the start's admission (``host_start.start_admission``, read-only before the store opens, which reads these
  rows and those past the remembered position, each by key), never to a clock pass. Rebuilt from a few extracted keys.

Every pass still reads each row it is handed and applies today's exact checks to it: the agenda only narrows which
rows a pass reads, never what it decides. A row the agenda names but no longer exists (deleted by a forget, or by an
older host) is cancelled when a pass meets it.

**Kept current.** :class:`Agenda` installs its hook in ``Store.put`` (``Store.journal_hook``, beside ``record_hook``),
the one write point of these five tables: the row and its entry are written in the row's own transaction. A failing
agenda write rolls back its savepoint alone and never fails the row's own write. The agenda's own commits (a repair, a
cancel, a rebuild) are derived and acknowledge nothing, so under group sync they are deferred to the Syncer's cycle
([ap:GVRRGJ] R2.11). Writes that bypass this process's ``put`` (another process's ``Store``, yesterday's host) are found
by rowid: ``INSERT OR REPLACE`` always takes a new, higher rowid, so the rows past each table's remembered highest
rowid (``meta.agenda_through``, [ap:BQKQDF] 87(3)) are exactly the rows another writer touched. ``due`` repairs from
them first (one ``MAX(rowid)`` a table when nothing moved), and so does every start. A new or dropped table, or a
failed agenda write, is rebuilt in full.

**Only what committed is believed** ([ap:NJTCZZ] item 2). What this process remembers (the rowids it derived at their
write point, which a repair need not derive again, and the position it last wrote) describes committed rows only: both
are held for the open transaction and taken on when the store reports its commit (``Store.journal_commit_hook``, beside
the Catalog's ``commit_hook``, at the commit or failure of ``Store.batch`` and of an unbatched journal ``put``); a
rollback drops them. So a row another writer commits under a rowid an abandoned write had taken is derived like any
other writer's, and a failed repair or rebuild leaves the remembered position where it committed. Either mode reaches
this the same way: a rollback happens only in those two funnels, never in the Syncer, which syncs what committed.
"""
import json
import math

KINDS = ('recovery', 'quota_episode', 'notice', 'watch', 'observer_publish', 'retirement', 'transition')
TABLES = {'recoveries': ('recovery',), 'quota_checks': ('quota_episode',),
          'observer_recoveries': ('observer_publish', 'notice', 'transition'), 'watch_coverage': ('watch',),
          'observations': ('retirement',)}
"""The journal tables the agenda is derived from, and the kinds each one feeds."""
THROUGH = 'agenda_through'
"""``meta`` key: ``{table: the highest rowid the agenda has derived, 'kinds': KINDS}`` ([ap:BQKQDF] 87(3)): a
position written by an agenda with other kinds is no position (its table is rebuilt, and no start trusts it)."""
TRANSITION_RELEASED = ('refused', 'cancelled')
"""restart_state.physical_pending's release by a recorded pre-stop refusal or cancellation."""
SCHEMA = ('CREATE TABLE IF NOT EXISTS agenda(kind TEXT NOT NULL, sid TEXT NOT NULL, rid TEXT NOT NULL, due_at REAL, '
          'PRIMARY KEY(kind, sid, rid))',
          'CREATE INDEX IF NOT EXISTS agenda_due ON agenda(due_at)')
DUE_LIMIT = 1000
OPERATOR_STATUSES = ('deferred_by_operator', 'cancelled_by_operator')  # quota_wake.OPERATOR_STATUSES
OPEN_NOTICES = ('due', 'sending')                                       # conductor_notice.OPEN
OPEN_WATCH = ('armed', 'checking', 'starting')
CLOSED_RECOVERY = ('completed', 'blocked', 'cancelled')
PUBLISH_RETRY = 30  # Host.publish_observer_reports: the notice queue's outage retry cadence
RETIREMENT_PHASES = ('intended', 'frozen', 'shutdown_authorized', 'shutdown_issued', 'uncertain',
                     'recovery_shutdown_authorized')
"""An observer owner's retirement still in flight: what ObservationLedger.recover_frozen_retirements finishes."""


def _number(value, default=0.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return float(value)


def _recovery(body):
    status = body.get('status')
    if status in CLOSED_RECOVERY:
        return {}
    return {'recovery': 0.0 if status == 'scheduled' else None}


def _quota_episode(body):
    status = body.get('status')
    if status in OPERATOR_STATUSES:
        # QuotaWake.tick reconciles an operator-stopped episode's receipt every tick. A receipt can exist only once a
        # Send may have been admitted (admit() retains `submission` first), and nothing moves a delivered one.
        if body.get('submission') and body.get('delivery_status') != 'sent':
            return {'quota_episode': 0.0}
        return {}
    if status == 'sent' or body.get('due_at') is None:
        return {}
    return {'quota_episode': max(_number(body.get('due_at')), _number(body.get('next_attempt_at')))}


def _observer(body):
    kinds = {}
    publication = body.get('publication')
    status = publication.get('status') if isinstance(publication, dict) else None
    if body.get('publication_enabled') is not False and status != 'confirmed':
        last = publication.get('last_attempt_at') if isinstance(publication, dict) else None
        kinds['observer_publish'] = _number(last) + PUBLISH_RETRY if last else 0.0
    notices = body.get('conductor_notices')
    if isinstance(notices, dict):
        due = [_number(entry.get('next_attempt_at')) for entry in notices.values()
               if isinstance(entry, dict) and entry.get('status') in OPEN_NOTICES]
        if due:
            kinds['notice'] = min(due)
    return kinds


def _watch(body):
    return {'watch': 0.0} if body.get('phase') in OPEN_WATCH and body.get('session') else {}


def _retirement(body):
    retirement = body.get('retirement')
    phase = retirement.get('phase') if isinstance(retirement, dict) else None
    return {'retirement': None} if phase in RETIREMENT_PHASES else {}


def _transition(body):
    """The static half of ``restart_state.physical_pending`` ([ap:BQKQDF] 128(2)): an entry for every operation row it
    could answer True for, or could not read (the start then fails on it as today); the dynamic half (the old host's
    witness, the gate file) stays the start's, on those rows only. Never raises."""
    transition = body.get('transition')
    if not transition:
        return {}
    if not isinstance(transition, dict):
        return {'transition': None}
    service = transition.get('service', {})
    if not isinstance(service, dict):
        return {'transition': None}
    if service.get('state') == 'ready':
        return {}
    if transition.get('host_stop_intended') or transition.get('requested_transition') not in TRANSITION_RELEASED:
        return {'transition': None}
    return {}


def _operation(body):
    """An ``observer_recoveries`` row's entries: its publication and notices, and its transition, each judged alone
    (a publication shape that fails to read drops only its own entries)."""
    try:
        kinds = _observer(body)
    except Exception:
        kinds = {}
    kinds.update(_transition(body))
    return kinds


_DERIVE = {'recoveries': _recovery, 'quota_checks': _quota_episode, 'observer_recoveries': _operation,
           'watch_coverage': _watch, 'observations': _retirement}


# @beacon[
#   id=opc@agenda.derive,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The agenda's one rule: a journal row's body to its entries ({kind: due_at}, NULL for open but no clock pass's) for the seven kinds (retirement: [ap:BQKQDF] 95; transition: 128(2)); pure; a body it cannot read owes nothing, except a recovery (open) and an operation row (the start's admission reads it, as today).,
# ]
def derive(table, body):
    """``{kind: due_at}``: the entries one journal row owes (none: it owes the clock nothing). Pure. A recovery row that
    cannot be read stays open (its session is walked at the next start, where reconstruction marks it); an operation
    row that cannot be read is the start admission's to read (it fails on it, as it always has)."""
    if not isinstance(body, dict):
        return ({'recovery': None} if table == 'recoveries' else
                {'transition': None} if table == 'observer_recoveries' else {})
    try:
        return _DERIVE[table](body)
    except Exception:
        return {}


# @beacon[
#   id=opc@agenda.attach,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Host.__init__'s seam, before the start walk: create the agenda table, rebuild it when it is new and repair it by rowid from the rows other writers touched since the last start (deferred commits: derived, acknowledging nothing), install its hooks at the journal tables' write point (Store.journal_hook, inside Store.put) and at the store's commit or rollback (Store.journal_commit_hook: what it remembers is taken on only when committed) and announce agenda: 1; a stand-in host with no store attaches nothing.,
# ]
def attach(host):
    """Attach the agenda to one core (``host.agenda``); a stand-in with no store answers None."""
    if getattr(host, 'store', None) is None or not hasattr(host, 'health_parts'):
        return None
    return Agenda(host)


class Agenda:
    """The agenda attached to one core: its table, its write-point and commit hooks, and its repair."""

    def __init__(self, host):
        self.host, self.store = host, host.store
        self.db = self.store.db
        self.own = {table: set() for table in TABLES}  # rowids this process derived at their write point: committed
        self.failures = 0
        self.through = None  # the position as committed (None: rebuild before any pass)
        self.held = []        # (table, rowid) derived at their write point in the open transaction
        self.written = None   # the position written in the open transaction
        created = self.ensure()
        self.store.journal_hook = self.journal_hook  # Store.put's seam: each journal row's entry in its own transaction
        self.store.journal_commit_hook = self.settle  # the store's commit or rollback: only a commit is believed
        if created or self.through is None:
            self.rebuild()
        else:
            self.catch_up()
        host.health_parts.append(self.health)

    # ------------------------------------------------------------------------------------------------ the table

    def create(self):
        for statement in SCHEMA:
            self.db.execute(statement)

    def ensure(self):
        """Create the table (as the Catalog makes its own) and load the remembered rowids. Answers whether it is new."""
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agenda'").fetchone()
        if not exists:
            with self.store.batch(defer_sync=True):  # derived, acknowledging nothing (R2.11)
                self.create()
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (THROUGH,)).fetchone()
        try:
            through = json.loads(row[0]) if row else None
            self.through = ({table: int(through[table]) for table in TABLES}
                            if isinstance(through, dict) and set(TABLES) <= set(through)
                            and through.get('kinds') == list(KINDS) else None)  # other kinds: rebuilt once
        except (TypeError, ValueError):
            self.through = None
        return not exists

    def heads(self):
        return {table: self.db.execute(f'SELECT COALESCE(MAX(rowid), 0) FROM {table}').fetchone()[0]
                for table in TABLES}

    def remember(self, heads):
        """Inside the open transaction: the rowids derived through, and the kinds derived, persisted with the entries.
        The agenda moves to that position only once the transaction commits (:meth:`settle`)."""
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                        (THROUGH, json.dumps({**heads, 'kinds': list(KINDS)}, sort_keys=True)))
        self.written = dict(heads)

    def settle(self, committed):
        """``Store.journal_commit_hook``: the open transaction committed (True) or failed and rolled back (False). A
        commit makes its write-point rowids this process's own and its written position the agenda's (the own rowids
        it covers are then forgotten); a rollback drops both, so no rowid an abandoned write took is trusted, and the
        position stays where it committed. Never raises into the store."""
        if not self.held and self.written is None:
            return
        held, written, self.held, self.written = self.held, self.written, [], None
        if not committed:
            return
        try:
            for table, rowid in held:
                self.own[table].add(rowid)
            if written is not None:
                self.through = written
                for table, seen in self.own.items():
                    seen.difference_update([rowid for rowid in seen if rowid <= written[table]])
        except Exception:
            self.own = {table: set() for table in TABLES}  # nothing it remembers is certain: every row re-derived
            self.through = None

    # ------------------------------------------------------------------------------------------- §9's three calls

    def schedule(self, kind, sid, rid, due_at):
        """Name one row's entry (inside the open transaction, or its own commit, deferred: R2.11)."""
        if kind not in KINDS:
            raise ValueError('unknown agenda kind: ' + str(kind))
        with self.store.batch(defer_sync=True):
            self.db.execute('INSERT OR REPLACE INTO agenda VALUES (?,?,?,?)', (kind, sid or '', rid or '', due_at))

    def cancel(self, kind, sid, rid):
        """Drop one entry (a pass met a row that is gone): derived, acknowledging nothing, so its commit is deferred
        under group sync ([ap:GVRRGJ] R2.11, line E 3); a lost cancel is cancelled again by the next pass that meets it."""
        with self.store.batch(defer_sync=True):
            self.db.execute('DELETE FROM agenda WHERE kind=? AND sid=? AND rid=?', (kind, sid or '', rid or ''))

    # @beacon[
    #   id=opc@agenda.due,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=What the clock owes now: entries whose due_at has come, by the (due_at) index, after repairing from any journal rows another writer wrote since (one MAX(rowid) a table when none); every clock pass reads this and live sessions only.,
    # ]
    def due(self, now, limit=DUE_LIMIT):
        """``[(kind, sid, rid, due_at)]`` due at ``now``, soonest first: one indexed range over the due entries."""
        self.catch_up()
        sql = 'SELECT kind, sid, rid, due_at FROM agenda WHERE due_at <= ? ORDER BY due_at, kind, sid, rid'
        args = (float(now),)
        if limit is not None:
            sql, args = sql + ' LIMIT ?', args + (int(limit),)
        return [tuple(row) for row in self.db.execute(sql, args)]

    def entries(self, kind):
        """``[(sid, rid, due_at)]`` of one kind whatever their due time (a start's walk: its open recoveries and
        watches), by the primary key."""
        self.catch_up()
        return [tuple(row) for row in self.db.execute('SELECT sid, rid, due_at FROM agenda WHERE kind=?', (kind,))]

    # ------------------------------------------------------------------------------------------------ upkeep

    def journal_hook(self, table, sid, rid, body, rowid):
        """``Store.put``'s journal seam: a row of one of the agenda's tables was just written, in its own transaction."""
        if table in TABLES:
            self.keep(table, sid, rid, body, rowid)

    def keep(self, table, sid, rid, body, rowid=None):
        """One journal row written: its entries, inside the row's own transaction. Never raises into the write. Its
        rowid is held with the transaction and becomes this process's own only if that transaction commits
        (:meth:`settle`)."""
        try:
            self.db.execute('SAVEPOINT agenda_keep')
        except Exception:
            self.failures += 1
            self.through = self.written = None  # rebuilt next: a position this transaction wrote no longer covers it
            return
        try:
            self.write(table, sid, rid, derive(table, body))
            if rowid is not None:
                self.held.append((table, rowid))
        except Exception:
            self.failures += 1
            self.through = self.written = None  # the next due() rebuilds: never a pass on a partial agenda
            try:
                self.db.execute('ROLLBACK TO agenda_keep')
            except Exception:
                pass
        finally:
            try:
                self.db.execute('RELEASE agenda_keep')
            except Exception:
                pass

    def write(self, table, sid, rid, kinds):
        sid, rid = sid or '', rid or ''
        for kind in TABLES[table]:
            if kind in kinds:
                self.db.execute('INSERT OR REPLACE INTO agenda VALUES (?,?,?,?)', (kind, sid, rid, kinds[kind]))
            else:
                self.db.execute('DELETE FROM agenda WHERE kind=? AND sid=? AND rid=?', (kind, sid, rid))

    def rows(self, table, after, through):
        """``(rowid, sid, rid, body)`` written in ``(after, through]``. An operation row's megabytes of evidence, and
        an observation's, are never decoded: SQLite extracts the few keys the rule reads (a body that is not JSON
        owes nothing)."""
        def key(path, fn='json_extract'):
            return f"CASE WHEN json_valid(body) THEN {fn}(body, '{path}') END"
        if table == 'observer_recoveries':
            for (rowid, sid, rid, valid, enabled_type, enabled, status, last, notices, kind, members, service_kind,
                 state, stop, requested) in self.db.execute(
                    f"SELECT rowid, sid, rid, json_valid(body), {key('$.publication_enabled', 'json_type')}, "
                    f"{key('$.publication_enabled')}, {key('$.publication.status')}, "
                    f"{key('$.publication.last_attempt_at')}, {key('$.conductor_notices')}, "
                    f"{key('$.transition', 'json_type')}, "
                    "CASE WHEN json_valid(body) AND json_type(body, '$.transition') = 'object' "
                    "THEN (SELECT count(*) FROM json_each(body, '$.transition')) END, "
                    f"{key('$.transition.service', 'json_type')}, "
                    f"{key('$.transition.service.state')}, {key('$.transition.host_stop_intended')}, "
                    f"{key('$.transition.requested_transition')} "
                    'FROM observer_recoveries WHERE rowid > ? AND rowid <= ? ORDER BY rowid', (after, through)).fetchall():
                if kind in (None, 'null', 'false') or (kind == 'object' and not members):
                    transition = None
                elif kind != 'object':
                    transition = True  # a shape physical_pending cannot read: the start reads the row (128(2))
                else:
                    transition = {'host_stop_intended': stop, 'requested_transition': requested}
                    if service_kind is not None:
                        transition['service'] = {'state': state} if service_kind == 'object' else None
                body = {'publication_enabled': (False if enabled_type == 'false' else True if enabled_type == 'true'
                                                else enabled),
                        'publication': {'status': status, 'last_attempt_at': last},
                        'conductor_notices': json.loads(notices) if isinstance(notices, str) else None,
                        'transition': transition}
                yield rowid, sid, rid, body if valid else None
            return
        if table == 'observations':
            for rowid, sid, rid, valid, phase in self.db.execute(
                    f"SELECT rowid, sid, rid, json_valid(body), {key('$.retirement.phase')} "
                    'FROM observations WHERE rowid > ? AND rowid <= ? ORDER BY rowid', (after, through)).fetchall():
                yield rowid, sid, rid, {'retirement': {'phase': phase}} if valid else None
            return
        for rowid, sid, rid, raw in self.db.execute(
                f'SELECT rowid, sid, rid, body FROM {table} WHERE rowid > ? AND rowid <= ? ORDER BY rowid',
                (after, through)).fetchall():
            try:
                body = json.loads(raw)
            except (TypeError, ValueError):
                body = None
            yield rowid, sid, rid, body

    def catch_up(self):
        """Derive the rows another writer wrote since (the rows past each remembered highest rowid), skipping those this
        process derived at their write point in a transaction that committed; a missing or broken agenda is rebuilt.
        A catch-up that fails leaves the position where it committed, so the next one derives the same rows again."""
        if self.through is None:
            self.rebuild()
            return
        heads = self.heads()
        if all(heads[table] <= self.through[table] for table in TABLES):
            return
        # Derived, acknowledging nothing: deferred under group sync (R2.11). A machine crash loses the entries and
        # meta.agenda_through together, so the next catch-up derives the same rows again.
        with self.store.batch(defer_sync=True):
            for table in TABLES:
                if heads[table] <= self.through[table]:
                    continue
                own = self.own[table]
                for rowid, sid, rid, body in self.rows(table, self.through[table], heads[table]):
                    if rowid not in own:
                        self.write(table, sid, rid, derive(table, body))
            self.remember(heads)

    # @beacon[
    #   id=opc@agenda.rebuild,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=The agenda from the journal tables, whole: at attach for a new or dropped table (or a lost meta.agenda_through), and after a failed agenda write; every entry re-derived by the one rule in one transaction, the position and the reset of the remembered rowids taken on only once it commits (a failed rebuild is owed again).,
    # ]
    def rebuild(self):
        """Every entry from the journal tables, in one transaction (a new or dropped table, or a failed write); once it
        commits, the position is the heads it read and every remembered rowid at or below them is forgotten
        (:meth:`settle`)."""
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agenda'").fetchone()
        with self.store.batch(defer_sync=True):  # derived, acknowledging nothing (R2.11)
            if not exists:
                self.create()
            heads = self.heads()
            self.db.execute('DELETE FROM agenda')
            for table in TABLES:
                for rowid, sid, rid, body in self.rows(table, 0, heads[table]):
                    kinds = derive(table, body)
                    if kinds:
                        self.write(table, sid, rid, kinds)
            self.remember(heads)

    def health(self):
        return {'agenda': 1}
