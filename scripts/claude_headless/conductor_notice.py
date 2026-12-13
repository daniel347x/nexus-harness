"""After a verified account switch, one factual notice to each affected program's CURRENT Conductor.

A full ``--account LABEL --close-idle`` switch ends observation-only waits by design (observations.py)
and leaves their owners idle: ``proved_loss`` gives a deliberately retired observer no recovery turn.
Without this, a program's Conductor would sit idle until a Manager remembered to re-arm it.

``stage`` (from ``restart_state.finalize_service``) adds one entry per program report to the operation's
own ``observer_recoveries`` row, only when an account switch reached its destination with verified
service: never a restored old login, a warm restart or a plain restart. ``ConductorNotices.tick`` (the
host's supervision tick) then delivers each entry once:

- the program's current Conductor is resolved at delivery (registry + live sessions, either backend);
  a Manager is never a recipient, and an unresolvable program is retried until ``EXPIRY``;
- recipient, message id and text are recorded BEFORE any send; a retry reconciles that exact id
  (the host's Claude receipt, OpenCode's prompt evidence) and never sends a second message;
- every resolved Conductor (Claude, OpenCode and Antigravity/Neon) gets ONE durable Mail notice with a
  deterministic ``conductor-notice:‹operation›:‹program›`` key; the mailbox's worker owns the native delivery,
  so a retry can never send a second message;
- a host build older than the store's breaking epoch (``StaleBuildError``) logs one warning and skips every
  further notice until the cutover's host restart: a live host is never crashed over it.

Watched work is never touched and no worker or Manager is continued; the Manager's index notice and
reports are unchanged.
"""
import asyncio
import inspect
import logging
import time

from engine.store import StaleBuildError   # W5-B.6: the engine's breaking-epoch gate (scripts/ is on sys.path)

from .manager_notice import bounded_notice, notice_value

RESTART_STAMP = {'v': 1, 'kind': 'restart', 'sender': 'host', 'sender_kind': 'host'}
"""The send stamp of every notice here (scripts/oc_stamp.py): a restart notice from the host, on either backend."""


EXPIRY = 6 * 3600   # a notice that cannot be delivered for this long is recorded as expired, never sent late
RETRY = 30          # the publication/notice outage cadence
SOON = 5            # after a resume: look again once the resumed Conductor is ready
SCAN = 5            # how often the tick reads the operation rows
OPEN = ('due', 'sending', 'staged')
# The tick decodes only rows holding a notice still open: an operation row can carry megabytes of switch evidence.
OPEN_NOTICE_ROWS = ("json_type(body, '$.conductor_notices') = 'object' AND EXISTS (SELECT 1 FROM "
                    "json_each(body, '$.conductor_notices') WHERE json_extract(value, '$.status') IN ("
                    + ', '.join(f"'{status}'" for status in OPEN) + "))")
ROWS_SHOWN = 12
ENDED = {'stopped': 'ended', 'detached': 'ended',
         'raced_completion': 'it ended on its own as the switch ran: read its result',
         'stop_uncertain': 'whether it ended is uncertain: check it',
         'stop_intended': 'whether it ended is uncertain: check it',
         'stop_failed': 'the host could not end it: check it'}


class Retry(Exception):
    def __init__(self, problem, delay=RETRY):
        super().__init__(problem)
        self.delay = delay


def switch_reached_destination(transition):
    """A full account switch whose service is verified on its destination: the only case that notifies."""
    request = (transition or {}).get('request') or {}
    return (request.get('kind') == 'account_switch' and request.get('mode') != 'warm'
            and transition.get('direction') != 'restore_old'
            and (transition.get('service') or {}).get('state') == 'ready')


def stage(owner, operation_id, now):
    """Under the caller's writer admission: one 'due' entry per program report, never reset once staged."""
    record = owner.read(operation_id)
    if not switch_reached_destination(record.get('transition')):
        return record
    notices = record.setdefault('conductor_notices', {})
    fresh = [key for key in record['pages'] if key != 'master' and key not in notices]
    for program in fresh:
        notices[program] = {'program': program, 'status': 'due', 'staged_at': now, 'next_attempt_at': 0,
                            'attempts': 0, 'recipient': None, 'message_id': None, 'text': None, 'problem': None}
    return owner._save(record) if fresh else record


def _watching(row):
    parts = []
    for obligation in row.get('obligations') or []:
        kind, target = obligation.get('kind'), obligation.get('target') or {}
        if target.get('socket'):
            parts.append('waiting on socket ' + notice_value(target['socket'], 80))
        elif target.get('session'):
            parts.append('waiting on ' + notice_value(target['session'], 80))
        elif kind == 'timer':
            parts.append('a ' + notice_value(obligation.get('seconds'), 16) + ' s timer')
        else:
            parts.append(notice_value(kind, 40))
    return ', '.join(parts) or 'an observation'


def compose(record, program, recipient):
    """The one notice a Conductor gets: what ended, that nothing else wakes it, and what to do."""
    from .observer_recovery import _group
    rows = [row for row in record['observations'] if _group(row) == ('program', program)]
    operation = record['operation_id']
    transition = record.get('transition') or {}
    label = ((transition.get('service') or {}).get('account') or {}).get('label') or transition['request'].get('account')
    lines = ['🔁 ACCOUNT SWITCH NOTICE from the Claude host (oc.sh claude_restart --account), not Dan.',
             f"The Claude host moved its sessions to the `{notice_value(label, 40)}` login (account switch "
             f"{notice_value(operation, 80)}). To free the old login it ended {len(rows)} background "
             f"wait{'s' if len(rows) != 1 else ''} in {notice_value(program, 80)} that only watched other work; "
             'the work they watched was not touched:']
    for row in rows[:ROWS_SHOWN]:
        session = (row.get('owner') or {}).get('session')
        chain = row.get('ownership_chain') or []
        who = 'you' if session == recipient['session'] else (chain[0].get('role') if chain else None) or 'session'
        lines.append(f"- {notice_value(session, 80)} ({notice_value(who, 20)}): "
                     f"\"{notice_value(row.get('purpose') or 'no description', 120)}\": {_watching(row)}; "
                     + ENDED.get(row.get('status'), 'state unknown: check it'))
    if len(rows) > ROWS_SHOWN:
        lines.append(f'- and {len(rows) - ROWS_SHOWN} more (the full record below).')
    lines += ["Nothing else will wake you for these. Check the work they were waiting on (a worker's Result or "
              "PARTIAL in its socket, `oc_seat.sh info ‹id›`), collect what has finished, and start again only the "
              'waits you still need. A worker or helper named above is idle now too: re-arm it (steer it, or '
              '`oc_seat.sh resume`) only if its work still needs that.',
              'If you are halted, keep your halt: this notice is a fact, not a resume. If nothing is waiting on '
              'these any more (you handed off, or you already re-armed), say so in one line and stop.']
    return bounded_notice('\n'.join(lines),
                          footer='Full record (read-only): bash scripts/claude_restart.sh --status ' + operation)


# @beacon[
#   id=opc@ConductorNotices,
#   slice_labels=opc-claude-restart,opc-addressing,
#   kind=ast,
#   comment=After a verified Claude account switch, enqueues each staged program's notice once on the injected Mail (or the engine store's own) for its CURRENT Conductor, every backend alike (Claude, OpenCode, Antigravity/Neon): the recipient and text are staged before the send, one deterministic conductor-notice:‹operation›:‹program› key makes a retry idempotent, the Mail row id is the recorded message id, a Claude Manager route stays refused, and no native session.send / oc_prompt is reached.,
# ]
class ConductorNotices:
    def __init__(self, host, clock=time.time, *, resolve=None, opencode=None):
        self.host, self.store, self.clock = host, host.store, clock
        self.resolve, self.opencode = resolve, opencode
        self.tasks = {}
        self.next_scan = 0
        self._stale_build = False   # W5-B.6: set once a breaking epoch fences this host; the restart clears it

    def entry(self, operation_id, program):
        record = self.store.get('observer_recoveries', '', operation_id)
        return record, (record.get('conductor_notices') or {}).get(program)

    def save(self, operation_id, program, **changes):
        from .observer_recovery import ObserverRecovery
        owner = ObserverRecovery(self.store)
        with owner._mutation(operation_id):
            record = owner.read(operation_id)
            entry = record['conductor_notices'][program]
            if entry.get('message_id') and changes.get('message_id', entry['message_id']) != entry['message_id']:
                raise ValueError('a notice id is immutable once recorded; never a second message')
            entry.update(changes)
            owner._save(record)
            return dict(entry)

    def tick(self, now):
        if self._stale_build or now < self.next_scan:
            return
        self.next_scan = now + SCAN
        agenda = getattr(self.host, 'agenda', None)
        if agenda is None:
            try:
                records = self.store.records('observer_recoveries', where=OPEN_NOTICE_ROWS)
            except StaleBuildError as error:
                self._stale_build_skip(error)
                return
        else:
            # Only the operations the agenda names with a notice due now: each row is read by its key.
            records = []
            for kind, sid, rid, _ in agenda.due(now):
                if kind == 'notice':
                    record = self.store.get('observer_recoveries', sid, rid)
                    if record is None:
                        agenda.cancel(kind, sid, rid)
                    else:
                        records.append(record)
        for record in records:
            for program, entry in (record.get('conductor_notices') or {}).items():
                if entry.get('status') not in OPEN or now < (entry.get('next_attempt_at') or 0):
                    continue
                key = (record['operation_id'], program)
                task = self.tasks.get(key)
                if task is None or task.done():
                    self.tasks[key] = asyncio.create_task(self.advance(*key))

    async def advance(self, operation_id, program):
        """Enqueue this program's one staged notice on Mail, whatever its Conductor's backend (P4)."""
        if self._stale_build:
            return
        record, entry = self.entry(operation_id, program)
        if entry is None or entry.get('status') not in OPEN:
            return
        try:
            if not entry.get('message_id'):
                if self.clock() - entry['staged_at'] > EXPIRY:
                    self.save(operation_id, program, status='expired')
                    return
                entry = await self.prepare(record, program, entry)
                if entry.get('status') not in OPEN:
                    return
            row = await asyncio.to_thread(self._mail_send, operation_id, program, entry['text'])
            self.save(operation_id, program, status='sent', sent_at=self.clock(), message_id=f"M-{row['id']}",
                      problem=None)
        except Retry as wait:
            self.expire_or_retry(operation_id, program, str(wait), wait.delay)
        except StaleBuildError as error:
            # W5-B.6: this host's build predates the store's breaking epoch. Never crash a live worker host: say it
            # once, leave the entry as it is, and skip every further notice until the cutover's host restart.
            self._stale_build_skip(error)
        except Exception as error:
            self.expire_or_retry(operation_id, program, type(error).__name__ + ': ' + str(error)[:300], RETRY)

    def _stale_build_skip(self, error):
        """One warning per process for a breaking epoch this build cannot satisfy; every later tick is a no-op."""
        if not self._stale_build:
            self._stale_build = True
            logging.getLogger(__name__).warning(
                'conductor notices skipped (stale build): %s', error)

    def _mail_send(self, operation_id, program, text):
        """One Mail.send, on the host's injected mailbox or (an outside tick) the engine store's own."""
        key = f"conductor-notice:{operation_id}:{program}"
        fields = dict(key=key, kind="notice", when="now", sender="engine", recipient=f"program:{program}",
                      program=program, body=text, authority="system", sender_actor="engine", sender_class="system",
                      author_kind="system_notice", wake_landed=False)
        mail = getattr(self.host, "mail", None)
        if mail is not None:
            mail.require_live()
            return mail.send(**fields)
        from engine.msg import Mail
        from engine.seats import Seats
        from engine.store import Store
        with Store.open() as store:
            Mail.ensure(store)
            mail = Mail(store, Seats(store))
            mail.require_live()
            return mail.send(**fields)

    def expire_or_retry(self, operation_id, program, problem, delay):
        _, entry = self.entry(operation_id, program)
        expired = self.clock() - entry['staged_at'] > EXPIRY
        self.save(operation_id, program, problem=problem, attempts=entry.get('attempts', 0) + 1,
                  next_attempt_at=self.clock() + delay, **({'status': 'expired'} if expired else {}))

    # @beacon[
    #   id=conductor-notice@prepare,
    #   slice_labels=opc-room-api,opc-addressing,
    #   kind=ast,
    #   comment=Use the default fresh off-thread Room resolver before durably staging a notice for EVERY resolved Conductor backend (Claude, OpenCode and Antigravity/Neon alike). Preserve Manager exclusion for a Claude route whose host state is readable; no native send happens here.,
    # ]
    async def prepare(self, record, program, entry):
        """Resolve the current Room holder, then durably stage the applicable notice before any send."""
        from .observer_recovery import _route, resolve_current_conductor
        value = (self.resolve or resolve_current_conductor)(program)
        route = _route(await value if inspect.isawaitable(value) else value)
        if route['status'] != 'resolved':
            raise Retry(route.get('problem') or 'no current Conductor found')
        if route['backend'] == 'claude':
            try:
                state = self.host.state(route['session'])
            except ValueError:
                return self.save(record['operation_id'], program, status='gone', recipient=route,
                                 problem='the registry names a Claude session this host does not know')
            if state.get('role') == 'Manager':
                return self.save(record['operation_id'], program, status='refused', recipient=route,
                                 problem='the registry row is a Manager conversation: never notified')
        return self.save(record['operation_id'], program, status='sending', recipient=route,
                         text=compose(record, program, route), problem=None)
