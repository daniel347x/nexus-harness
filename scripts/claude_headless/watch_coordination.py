"""Watch coverage, not a scheduler: one throttled observer on the host's supervision loop.

Pages elect; an exact conversation incarnation and a witnessed timer prove coverage. Nothing
here scans programs, stops tasks, continues a Manager's old turn or selects quota policy.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
import uuid

CADENCE = 60
GRACE = 600
NOTICE_STAMP = {"v": 1, "kind": "notice", "sender": "host", "sender_kind": "host"}
"""The send stamp of a watch notice (scripts/oc_stamp.py): the host's own notice, on either backend."""


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def unknown(reason="coverage state unreadable"):
    return {"selected": None, "health": "unknown", "covering": False, "owner": "primary", "reason": reason,
            "observed_at": None, "revision": 0, "last_check_at": None, "next_wake_at": None}


INBOX = 'inbox'   # oc_managers.INBOX_ID: the inbox agent's election id and its one registration slot (watch:inbox)


def read_inbox():
    """The inbox agent for election, read off its state file (oc_inbox_agent.status, no host call), with the tri-state
    liveness of an OpenCode inbox session (`alive`: True, False or None when unreadable) and the session it succeeded.
    A cc- inbox's liveness comes from this host's own records in health(), never a call back into it. Unreadable →
    None: never elected."""
    try:
        import oc_inbox_agent
        state = oc_inbox_agent.load()
        report = oc_inbox_agent.status(state=state, check_host=False)
        sid = report.get('session')
        report['successor_of'] = ((state.get('sessions') or {}).get(sid) or {}).get('successor_of') if sid else None
        report['alive'] = None
        if sid and str(sid).startswith('ses_') and report.get('status') in ('covering', 'starting'):
            alive, why = oc_inbox_agent.host_alive(sid)
            report.update(alive=alive, host=why)
            if alive is False:
                report.update(status='overdue', reason=f'{why}: the Manager restarts the inbox agent')
        return report
    except Exception:
        return None


# @beacon[
#   id=opc@WatchCoordination,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=One durable watch-coverage owner on existing supervision: newest-page election (else the registered inbox agent, its own slot watch:inbox) stays separate from witnessed timer and conversation health, with exact primary-only transition notices and explicit action acknowledgments. The inbox counts toward notices only while it covers, so its start and a covered handoff send the primary nothing. Never schedules checks or signals tasks.,
# ]
class WatchCoordination:
    def __init__(self, host, clock=time.time, reader=None, process_witness=None, opencode=None):
        self.host, self.store, self.clock = host, host.store, clock
        self.reader = reader or self.read_directory
        if process_witness is None:
            from .host import witness
            process_witness = witness
        self.witness = process_witness
        self.opencode = opencode or self.open_code
        self.task, self.next_observation, self.error = None, 0, None
        self.notice_error = None
        self.deliveries = {}  # transient notice admissions, never per-session observation loops
        self.directory = None

    def load(self):
        value = self.store.get('watch_coverage', '', 'state')
        if value is None:
            return unknown('not observed yet')
        if not isinstance(value, dict) or value.get('health') not in ('starting', 'covering', 'overdue', 'stopped', 'unknown'):
            raise ValueError('invalid coverage state')
        return value

    def save(self, table, key, body):
        self.store.put(table, '', body, key)
        self.host.changed.set()

    def open_registrations(self):
        """The registrations still armed, checking or starting: the agenda's watch entries, each row read by its key
        (contract rev 1 §9); without an agenda (a stand-in host), every coverage row, as before."""
        agenda = getattr(self.host, 'agenda', None)
        if agenda is None:
            return self.store.records('watch_coverage')
        rows = []
        for sid, rid, _ in agenda.entries('watch'):
            row = self.store.get('watch_coverage', sid, rid)
            if row is None:
                agenda.cancel('watch', sid, rid)
            else:
                rows.append(row)
        return rows

    def notice_floor(self):
        """The highest notice rowid now: every notice of a revision begun now is written past it."""
        return self.store.db.execute('SELECT COALESCE(MAX(rowid), 0) FROM watch_notices').fetchone()[0]

    def revision_notices(self, value):
        """The notices a revision may own: those written since it began (``notice_floor``, kept in the coverage state
        when its revision moves; ``INSERT OR REPLACE`` always takes a new, higher rowid), oldest first. A state written
        before the floor existed reads every notice, as before."""
        floor = value.get('notice_floor')
        floor = floor if type(floor) is int and floor >= 0 else 0
        return [json.loads(row[0]) for row in self.store.db.execute(
            'SELECT body FROM watch_notices WHERE rowid > ? ORDER BY rowid', (floor,))]

    async def read_directory(self):
        """Read the shared election/routing directory without a synchronous call back into this host."""
        import oc_managers as managers
        # A fixture host has no real directory to consult, just as it has no real CLI to probe.
        if getattr(self.host, 'launch_builder', None) is not None:
            raise RuntimeError('a stand-in host needs an injected watch directory')
        # read_conversations keeps the Managers alone (oc_doorbells.manager_scopes; line C2's own read asks inventory
        # by role): only they are read, each by its key off the cards' role index, never every record.
        records_where = getattr(self.host, 'records_where', None)
        records = (records_where("role='Manager'") if records_where is not None
                   else {sid: self.store.fresh(r, text) for sid, r, text in self.store.cached_sessions()})
        records.update({sid: json.loads(json.dumps(s.record)) for sid, s in self.host.sessions.items()
                        if s.record.get('role') == 'Manager'})
        (newest, pages), (convs, ok, notes), inbox = await asyncio.wait_for(asyncio.gather(
            managers.read_pages(), asyncio.to_thread(managers.read_conversations, list(records.values())),
            asyncio.to_thread(read_inbox)), 35)
        if newest is None:
            raise RuntimeError('current primary and page election unreadable')
        return managers.assemble(newest, pages, convs, ok, {}, notes=notes, inbox=inbox)

    def registration(self, selected):
        return self.store.get('watch_coverage', '', 'watch:' + selected) if selected else None

    def health(self, selected, registration, now):
        """Idle with an armed timer is healthy; idle alone, a page or a live process never is."""
        if not selected:
            return 'stopped', 'no watch covers; the primary keeps its own check-in'
        r = registration
        agent = ((self.directory or {}).get('inbox_agent') or {}) if selected == INBOX else None
        if agent is not None and agent.get('status') == 'overdue':
            return 'overdue', f"the inbox agent is overdue: {agent.get('reason')}"
        if r is None:
            return 'unknown', ('the inbox agent has no registered completed check and armed timer' if agent is not None
                               else 'selected page has no registered completed check and timer')
        if r.get('phase') in ('stopped', 'superseded', 'closed', 'lost'):
            return 'stopped', r.get('reason') or r['phase']
        if r.get('phase') == 'starting':
            return 'starting', 'first completed check and armed timer not yet registered'
        if r.get('phase') not in ('armed', 'checking') or not finite(r.get('last_check_at')) or not finite(r.get('next_wake_at')):
            return 'unknown', 'completed check or wake deadline unreadable'
        row = next((s for s in (self.directory or {}).get('sessions', []) if s['id'] == selected), None)
        bound = ((row or {}).get('conversation') or {}).get('id')
        if agent is not None:
            # The inbox's own proof: its registration belongs to the current inbox session (or, through a covered
            # handoff, the one it succeeded, until the successor arms its own) and that session is proved alive.
            current = agent.get('session')
            if not current or r.get('conversation') not in (current, agent.get('successor_of')):
                return 'unknown', 'the registered check-in belongs to no current inbox agent session'
            if str(current).startswith('cc-'):
                try:
                    record = self.host.state(current)
                except Exception:
                    return 'unknown', 'inbox agent session unreadable'
                if (record.get('owner') != 'host' or record.get('state') != 'ready' or record.get('infrastructure_error')
                        or record.get('quota_halt')
                        or (r['conversation'] == current and record.get('generation') != r.get('generation'))):
                    return 'unknown', 'the inbox agent session is not currently observable'
            elif agent.get('alive') is not True:
                return 'unknown', f"inbox agent session liveness unproved ({agent.get('host') or 'not read'})"
        elif bound and bound != r['conversation']:
            return 'unknown', 'selected page now names a different watch conversation'
        elif r['conversation'].startswith('cc-'):
            try:
                record = self.host.state(r['conversation'])
            except Exception:
                return 'unknown', 'watch conversation unreadable'
            if record.get('owner') == 'gone':
                return 'stopped', 'watch process loss proved'
            if (record.get('generation') != r['generation'] or record.get('owner') != 'host'
                    or record.get('infrastructure_error') or record.get('quota_halt')
                    or record.get('state') != 'ready' or record.get('setting_control_pending')
                    or record.get('settings_mismatch')):
                return 'unknown', 'registered watch generation is not currently observable'
        elif self.directory is None or r['conversation'] not in self.directory.get('conversations', {}):
            return 'unknown', 'OpenCode watch conversation unavailable'
        deadline = r.get('progress_at', r['next_wake_at'])
        if now > deadline + GRACE:
            return 'overdue', 'registered wake or checking progress is over 10 minutes overdue'
        if r['phase'] == 'armed' and now < r['next_wake_at']:
            timer = r.get('timer') or {}
            if not timer.get('witness') or self.witness(timer.get('pid')) != timer['witness']:
                return 'unknown', 'registered timer process is missing or unproved'
        return 'covering', ('check in progress within its registered grace' if r['phase'] == 'checking'
                            else 'completed check and witnessed wake deadline registered')

    def status(self):
        """Read-only, including freshness and local process evidence; unavailable never means healthy."""
        try:
            value = self.load()
            if self.error or not finite(value.get('observed_at')) or not 0 <= self.clock() - value['observed_at'] <= 120:
                return {**value, 'health': 'unknown', 'covering': False, 'owner': 'primary',
                        'reason': self.error or 'coverage observation is stale or not yet available'}
            health, reason = self.health(value.get('selected'), self.registration(value.get('selected')), self.clock())
            # The eight newest notices by rowid (the order a whole read returned them in), never every notice.
            notices = [json.loads(row[0]) for row in self.store.db.execute(
                'SELECT body FROM watch_notices ORDER BY rowid DESC LIMIT 8')][::-1]
            return {**value, 'health': health, 'reason': reason, 'covering': health == 'covering',
                    'owner': 'watch' if health == 'covering' else 'primary',
                    'notices': [{k: n.get(k) for k in ('notice_id', 'revision', 'recipient', 'message_uuid', 'status',
                                                      'receipt', 'failure')} for n in notices]}
        except Exception:
            return unknown()

    async def update(self, *, action, session=None, page=None, conversation=None, generation=None,
                     timer_id=None, timer=None, last_check_at=None, next_wake_at=None, revision=None):
        """Explicit CLI hooks. Page creation is starting; arm is called by the actual timer before it sleeps."""
        import oc_managers as managers
        directory = await self.reader()
        self.directory = directory
        now = self.clock()
        if action == 'ack':
            await self.observe(directory)
            target = managers.current_target(directory, primary=True)
            value = self.load()
            if (not conversation or (target.get('conversation') or {}).get('id') != conversation
                    or value['revision'] != revision):
                return {'acknowledged': False, 'reason': 'primary or revision changed; read current coverage again',
                        'coverage': self.status()}
            value['obligation'] = {**(value.get('obligation') or {}), 'acknowledged_by': conversation,
                                   'primary': conversation, 'acknowledged_at': now}
            self.save('watch_coverage', 'state', value)
            return {'acknowledged': True, 'coverage': self.status()}
        if session == INBOX:
            r = self.inbox_hook(directory, action, conversation, generation, timer_id, timer, last_check_at,
                                next_wake_at, now)
            if 'phase' not in r:   # refused: nothing registered
                return {**r, 'coverage': await self.observe(directory)}
            self.save('watch_coverage', 'watch:' + INBOX, r)
            self.next_observation = 0
            return {'registered': True, 'coverage': await self.observe(directory)}
        session = managers.norm(session)
        row = next((s for s in directory['sessions'] if s['id'] == session and s['kind'] == 'sub'), None)
        if not row or page not in (row.get('page'), row.get('page_uuid')):
            raise ValueError('watch hook requires its exact sub-session and page')
        selected = managers.current_watch(directory)['id']
        old = self.registration(session) or {}
        if action in ('close', 'stop'):
            # Close can be published by the CLI that closed the page, even after its tag was removed.
            r = {**old, 'session': session, 'page': row['page_uuid'], 'phase': 'closed' if action == 'close' else 'stopped',
                 'reason': 'watch page closed' if action == 'close' else 'watch owner stood down', 'updated_at': now}
        elif action == 'starting':
            r = {**old, 'session': session, 'page': row['page_uuid'], 'phase': 'starting',
                 'conversation': conversation, 'generation': generation, 'updated_at': now}
        else:
            if selected != session or row['state'] != 'open':
                return {'registered': False, 'reason': 'not the selected open watch; stand down, no re-arm',
                        'coverage': await self.observe(directory)}
            if not conversation or not conversation.startswith(('cc-', 'ses_')):
                raise ValueError('watch registration needs the calling conversation')
            if conversation.startswith('cc-'):
                record = self.host.state(conversation)
                if record.get('role') != 'Manager' or record.get('owner') != 'host' or record.get('generation') != generation:
                    raise ValueError('watch generation is not the live registered Manager')
            elif conversation not in directory.get('conversations', {}):
                raise ValueError('OpenCode watch conversation is not registered')
            bound = (row.get('conversation') or {}).get('id')
            if bound and bound != conversation:
                raise ValueError('watch page belongs to a different conversation')
            if action == 'arm':
                self.check_arm(old, now, last_check_at, next_wake_at, timer_id, timer)
                r = {'session': session, 'page': row['page_uuid'], 'phase': 'armed', 'conversation': conversation,
                     'generation': generation, 'last_check_at': last_check_at, 'next_wake_at': next_wake_at,
                     'timer_id': timer_id, 'timer': timer, 'updated_at': now}
            elif action in ('wake', 'progress'):
                if (old.get('conversation') != conversation or old.get('generation') != generation
                        or old.get('phase') not in ('armed', 'checking')
                        or (action == 'wake' and old.get('timer_id') != timer_id)):
                    return {'registered': False, 'reason': 'stale wake or no current registration', 'coverage': self.status()}
                r = {**old, 'phase': 'checking', 'progress_at': now, 'updated_at': now}
            else:
                raise ValueError('unknown watch action')
        self.save('watch_coverage', 'watch:' + session, r)
        self.next_observation = 0  # explicit lifecycle publication is reconciled on the next supervision tick
        return {'registered': True, 'coverage': await self.observe(directory)}

    def check_arm(self, old, now, last_check_at, next_wake_at, timer_id, timer):
        """The one arm proof, a page's and the inbox's alike: a completed check within 10 minutes (and after any
        stand-down of this slot), a future wake within 2 hours, and the actual timer process by its start witness."""
        if (not finite(last_check_at) or not 0 <= now - last_check_at <= GRACE
                or (old.get('phase') in ('superseded', 'stopped', 'closed', 'lost')
                    and last_check_at < old.get('updated_at', 0))
                or not finite(next_wake_at) or not 0 < next_wake_at - now <= 7200
                or not timer_id or not isinstance(timer, dict) or not timer.get('witness')
                or self.witness(timer.get('pid')) != timer['witness']):
            raise ValueError('arm needs a completed check, actual timer process and future wake (at most 2 hours)')

    def inbox_hook(self, directory, action, conversation, generation, timer_id, timer, last_check_at, next_wake_at,
                   now):
        """The inbox agent's timer hooks on its one slot, watch:inbox (oc.sh timer --watch --inbox). Arm: only while
        it is the elected watch (no #mgr-watch page open), from the current registered inbox session proved alive,
        with check_arm's proof. Wake, progress and stop: only from the conversation holding the registration (so a
        handed-over predecessor never stops its successor's). → the registration to save, or {registered: False,
        reason} with nothing registered; an identity it cannot prove raises."""
        import oc_managers as managers
        agent = directory.get('inbox_agent') or {}
        elected = managers.current_watch(directory)['id'] == INBOX
        old = self.registration(INBOX) or {}
        if action in ('wake', 'progress', 'stop'):
            if (not conversation or old.get('conversation') != conversation
                    or (action != 'stop' and (old.get('phase') not in ('armed', 'checking')
                                              or (action == 'wake' and old.get('timer_id') != timer_id)))):
                return {'registered': False, 'reason': 'stale wake or no current check-in registration of yours: '
                                                       'stand down, re-arm nothing'}
            if action == 'stop':
                return {**old, 'phase': 'stopped', 'reason': 'the inbox agent stood its check-in down',
                        'updated_at': now}
            if not elected:
                return {'registered': False, 'reason': 'a #mgr-watch page runs the watch: stand down, re-arm nothing'}
            return {**old, 'phase': 'checking', 'progress_at': now, 'updated_at': now}
        if action != 'arm':
            raise ValueError('unknown inbox watch action')
        if not elected:
            return {'registered': False, 'reason': 'not the elected watch (a #mgr-watch page runs it, or no inbox agent '
                                                   'covers): stand down, re-arm nothing'}
        if not conversation or conversation != agent.get('session'):
            raise ValueError('inbox watch registration needs the current inbox agent session')
        if conversation.startswith('cc-'):
            record = self.host.state(conversation)
            if record.get('owner') != 'host' or record.get('generation') != generation:
                raise ValueError('inbox watch generation is not the live registered inbox agent')
        elif agent.get('alive') is not True:
            raise ValueError(f"inbox agent session liveness unproved ({agent.get('host') or 'not read'})")
        self.check_arm(old, now, last_check_at, next_wake_at, timer_id, timer)
        return {'session': INBOX, 'kind': 'inbox', 'page': agent.get('page'), 'phase': 'armed',
                'conversation': conversation, 'generation': generation, 'last_check_at': last_check_at,
                'next_wake_at': next_wake_at, 'timer_id': timer_id, 'timer': timer, 'updated_at': now}

    def proved_loss(self, record):
        """The existing supervisor proves loss; do not change its Manager-continuation exclusion."""
        try:
            self._proved_loss(record)
        except Exception:
            self.error = 'watch loss publication unreadable; coverage unproved'
            self.next_observation = 0

    def _proved_loss(self, record):
        for r in self.open_registrations():
            if (r.get('conversation') == record['execution_id'] and r.get('generation') == record['generation']
                    and r.get('phase') in ('armed', 'checking', 'starting')):
                self.save('watch_coverage', 'watch:' + r['session'], {**r, 'phase': 'lost',
                          'reason': 'watch process loss proved', 'updated_at': self.clock()})
                # The loss hook is already proof; an immediate pass is not another process observation.
                self.next_observation = 0

    # @beacon[
    #   id=opc@WatchCoordination.tick,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=Launch at most one bounded asynchronous coverage observation per minute from Supervisor.tick; explicit lifecycle hooks reconcile immediately. Quiet healthy coverage sends no primary turn.,
    # ]
    def tick(self, now):
        if (self.task is None or self.task.done()) and now >= self.next_observation:
            self.next_observation = now + CADENCE
            self.task = asyncio.create_task(self.advance())

    async def observe(self, directory):
        import oc_managers as managers
        self.directory = directory
        now = self.clock()
        chosen = managers.current_watch(directory)['id']
        for r in self.open_registrations():
            if r.get('session') and r['session'] != chosen and r.get('phase') in ('armed', 'checking', 'starting'):
                self.save('watch_coverage', 'watch:' + r['session'], {**r, 'phase': 'superseded',
                          'reason': 'superseded; re-selection does not restore a retired timer', 'updated_at': now})
        r = self.registration(chosen)
        health, reason = self.health(chosen, r, now)
        try:
            previous = self.load()
        except Exception:
            previous = unknown()
        target = managers.current_target(directory, primary=True)
        primary = (target.get('conversation') or {}).get('id')
        generation = self.host.state(primary).get('generation') if primary and primary.startswith('cc-') else None
        # The inbox agent counts only while it covers, and as a role, not a session: its start, a check-in it has not
        # armed yet and a covered handoff to its successor change nothing the primary must act on.
        inbox = chosen == INBOX
        counted = None if inbox and health != 'covering' else chosen
        signature = [counted, health == 'covering', None if inbox else (r or {}).get('conversation'),
                     None if inbox else (r or {}).get('generation'), primary, generation]
        changed = signature != previous.get('signature')
        revision = self.store.next_watch_revision() if changed else previous.get('revision', 0)
        floor = self.notice_floor() if changed else previous.get('notice_floor')
        obligation = previous.get('obligation') if not changed else None
        if obligation and obligation.get('primary') != primary:
            obligation = None
        obligation = obligation or {'revision': revision, 'primary': primary,
                                    'action': 'stand_down_own_timers' if health == 'covering' else 'check_now_restore_loop'}
        value = {**previous, 'selected': chosen, 'health': health, 'reason': reason, 'covering': health == 'covering',
                 'owner': 'watch' if health == 'covering' else 'primary', 'revision': revision, 'signature': signature,
                 'last_check_at': (r or {}).get('last_check_at') or previous.get('last_check_at'),
                 'next_wake_at': (r or {}).get('next_wake_at'), 'observed_at': now, 'obligation': obligation,
                 'had_watch': bool(counted or previous.get('had_watch')), 'notice_floor': floor}
        self.error = None
        if changed:
            self.save('watch_coverage', 'state', value)
        else:
            # The minute's refresh with nothing changed (no new revision, no new obligation) acknowledges nothing outside
            # the store: deferred under group sync, so the clock passes' steady state makes no inline sync (R2.11).
            with self.store.deferred():
                self.save('watch_coverage', 'state', value)
        return self.status()

    async def advance(self):
        """No sleeping per session; directory and network work stays off the supervision critical path."""
        directory = None
        try:
            directory = await self.reader()
            await self.observe(directory)
        except Exception as error:
            self.error = type(error).__name__ + ': coverage observation unavailable'
            try:
                if self.store.get('watch_coverage', '', 'state') is None:
                    return  # no known watch/obligation to publish; unknown health needs no invented durable state
                previous = self.load()
                value = {**previous, 'health': 'unknown', 'covering': False, 'owner': 'primary',
                         'reason': self.error, 'observed_at': self.clock()}
                if previous.get('covering'):
                    revision = self.store.next_watch_revision()
                    value.update(revision=revision, signature=None, notice_floor=self.notice_floor(),
                                 obligation={'revision': revision,
                                             'action': 'check_now_restore_loop', 'primary': None})
                self.save('watch_coverage', 'state', value)
            except Exception:
                return
        # Retain old admitted receipts, but create only the current obligation for the current primary.
        try:
            value = self.load()
            notices = self.revision_notices(value)  # the current revision's are among them; older ones are filtered
            for notice in notices:
                if notice['revision'] == value['revision'] and notice['status'] not in ('sent', 'uncertain', 'not_delivered'):
                    await self.reconcile(notice)
            value = self.load()
            if not value.get('had_watch'):
                return
            directory = directory or await self.reader()
            import oc_managers as managers
            target = managers.current_target(directory, primary=True)
            recipient = (target.get('conversation') or {}).get('id')
            if not recipient:
                return  # obligation remains durable for the next primary; never use the inbox
            if (value.get('obligation') or {}).get('acknowledged_by') == recipient:
                return
            matching = [n for n in notices if n['revision'] == value['revision'] and n['recipient'] == recipient]
            notice = max(matching, key=lambda n: n.get('attempt', 0)) if matching else None
            attempt = (notice.get('attempt', 0) + 1) if notice and notice['status'] == 'not_delivered' else 0
            if attempt:
                notice = None  # retain the proved never-delivered receipt, make a new factual notice attempt
            key = hashlib.sha256(f"{value['revision']}:{recipient}:{attempt}".encode()).hexdigest() if notice is None else notice['notice_id']
            if notice is None:
                mid = str(uuid.uuid4()) if recipient.startswith('cc-') else 'msg_' + uuid.uuid4().hex
                notice = {'notice_id': key, 'revision': value['revision'], 'recipient': recipient,
                          'message_uuid': mid, 'status': 'pending', 'created_at': self.clock(), 'attempt': attempt,
                          'submitted': self.message(value)}
                self.save('watch_notices', key, notice)
            if notice['status'] not in ('sent', 'admitted', 'uncertain'):
                running = self.deliveries.get(key)
                if running is None or running.done():
                    self.deliveries[key] = asyncio.create_task(self.deliver(notice))
                    # Admission may await a busy primary's command lock or Workflowy readiness.
                    # Never hold coverage observation behind that wait.
                    await asyncio.sleep(0)
        except Exception as error:
            self.notice_error = type(error).__name__ + ': coverage notice pending'

    def message(self, value):
        agent = (self.directory or {}).get('inbox_agent') or {}
        covers = ('The inbox agent covers the check-in, as no #mgr-watch page is open: what it finds reaches you in '
                  'its batch. ' if value.get('selected') == INBOX else 'The selected watch covers. ')
        resume = (' The inbox agent can run this check-in instead: tell it to resume (oc.sh steer --manager inbox).'
                  if value.get('selected') in (None, INBOX) and agent.get('status') in ('covering', 'starting') else '')
        instruction = (covers + 'Re-read current coverage, then stop ONLY your own check-in and '
                       'self-started quota timers (Claude TaskStop, OpenCode your own background shell). Let a sweep '
                       'already in progress finish; do not arm a duplicate recurring loop.' if value['covering'] else
                       'No selected watch has confirmed current coverage. Re-read current coverage, check programs '
                       'and the quota of every subscription (oc.sh usage) NOW, and restore your own check-in and quota cadence while needed. '
                       'Use the retained last check below, not a fresh 45-minute delay. Never revive quota50.py.' + resume)
        return (f"WATCH COVERAGE NOTICE — factual coordination, not Dan and not a continuation of an old turn.\n"
                f"Revision {value['revision']}; selected {value.get('selected')}; health {value['health']}. "
                f"Reason: {value['reason']}.\nLast completed check: {value.get('last_check_at')}; "
                f"next registered wake: {value.get('next_wake_at')} (Unix seconds).\n{instruction}\n"
                "Read bash scripts/oc.sh managers --json before acting; a stale notice is not an instruction to "
                "change timers blindly. After acting, acknowledge its CURRENT revision with "
                "bash scripts/oc.sh timer --coverage-ack REV. Delivery is not proof of action. "
                "Never stop another session's timer; a deliberately requested faster stall watch keeps its owner. "
                "Account switching and program decisions stay with the primary. [ap:DRIVZS] [ap:XLM018]")

    async def eligible(self, notice, *, fresh=True):
        import oc_managers as managers
        directory = await self.reader() if fresh else self.directory
        target = managers.current_target(directory, primary=True)
        try:
            if fresh:
                await self.observe(directory)
        except Exception:
            # Unreadable coverage must not prevent its factual fallback notice. Never admit
            # a positive takeover notice unless fresh observation still proves coverage.
            if self.load().get('covering'):
                return False
        value = self.load()
        return (not self.host.stopping and value['revision'] == notice['revision']
                and (value.get('obligation') or {}).get('acknowledged_by') != notice['recipient']
                and (target.get('conversation') or {}).get('id') == notice['recipient'])

    async def reconcile(self, notice):
        """An exact admission is never retargeted or semantically replayed, even after a lost reply."""
        if notice['recipient'].startswith('cc-'):
            receipt = self.store.get('receipts', notice['recipient'][3:], notice['message_uuid'])
        elif notice.get('attempted'):
            receipt = await self.opencode('receipt', notice)
        else:
            receipt = None
        if receipt:
            notice['receipt'] = receipt
            if (receipt.get('submitted') != notice['submitted'] or
                    (notice.get('generation') is not None and receipt.get('generation') != notice['generation'])):
                notice.update(status='uncertain', failure='exact notice body differs; never replay')
            else:
                from .host import released_receipt
                delivered = any(receipt.get(k) for k in ('acknowledged', 'delivered', 'started', 'completed'))
                gone = (notice['recipient'].startswith('cc-') and
                        self.host.state(notice['recipient']).get('owner') == 'gone')
                released = released_receipt(receipt)
                never_delivered = receipt.get('status') == 'withheld' or (
                    receipt.get('written') is False and not receipt.get('intent_cursor') and (released or gone))
                uncertain = released or gone or receipt.get('status') in ('uncertain', 'cancelled')
                notice.update(status='sent' if delivered else 'not_delivered' if never_delivered else
                              'uncertain' if uncertain else 'admitted', receipt=receipt)
            self.save('watch_notices', notice['notice_id'], notice)
            return True
        if notice.get('status') == 'admitted' and notice['recipient'].startswith('ses_'):
            notice.update(status='uncertain', failure='admitted OpenCode notice is absent; effects unknown, never replay')
            self.save('watch_notices', notice['notice_id'], notice)
            return True
        return False

    async def deliver(self, notice):
        try:
            if await self.reconcile(notice):
                return
            if not await self.eligible(notice, fresh=False):
                notice['status'] = 'superseded'
                return
            if notice['recipient'].startswith('cc-'):
                record = self.host.state(notice['recipient'])
                record = await self.host.reconnect(execution_id=notice['recipient'], generation=record['generation'])
                session = self.host.sessions.get(notice['recipient'][3:])
                if not session or not record.get('initialized') or record.get('setting_control_pending'):
                    return  # observe readiness next tick, no private initialization loop
                async def admission_check():
                    if not await self.eligible(notice):
                        notice['status'] = 'superseded'
                        return False
                    notice.update(generation=session.generation, attempted=True, status='sending')
                    self.save('watch_notices', notice['notice_id'], notice)
                    return True
                await session.send(notice['message_uuid'], notice['submitted'], notice['submitted'], steer=True,
                                   admission_check=admission_check, stamp=NOTICE_STAMP)
            else:
                # Reuse OpenCode's caller-chosen native ID and exact inbox/history evidence.
                if not await self.eligible(notice):
                    return
                notice.update(attempted=True, status='sending')
                self.save('watch_notices', notice['notice_id'], notice)
                receipt = await self.opencode('send', notice)
                if receipt:
                    notice.update(receipt=receipt, status='sent' if receipt.get('delivered') else 'admitted')
            await self.reconcile(notice)
        except Exception as error:
            notice['failure'] = type(error).__name__
            # Retrying observation and the SAME unadmitted UUID is safe; a receipt always wins.
            if not await self.reconcile(notice):
                notice['status'] = 'pending'
        finally:
            self.save('watch_notices', notice['notice_id'], notice)

    async def open_code(self, action, notice):
        def run():
            from oc_client import oc_prompt, prompt_evidence
            sid, mid = notice['recipient'], notice['message_uuid']
            if action == 'send':
                code, item = oc_prompt(sid, notice['submitted'], delivery='steer', id=mid,
                                       metadata={'stamp': NOTICE_STAMP})
                if code >= 400:
                    raise RuntimeError('OpenCode notice admission unavailable')
                state = 'pending'
            else:
                state, item = prompt_evidence(sid, mid)
            if not item:
                return None
            text = ((item.get('payload') or {}).get('text') if state == 'pending' else
                    ''.join(part.get('text', '') for part in item.get('content', [])
                            if isinstance(part, dict) and part.get('type') == 'text'))
            return {'message_uuid': mid, 'submitted': text, 'delivered': state == 'delivered', 'native': item}
        return await asyncio.wait_for(asyncio.to_thread(run), 35)

    async def shutdown(self):
        tasks = [task for task in (self.task, *self.deliveries.values()) if task and not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
