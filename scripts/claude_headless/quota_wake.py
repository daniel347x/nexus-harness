"""One durable five-hour recovery-check notice, independent of native session lifetime."""
import asyncio
from datetime import datetime
import math
import uuid


def reset_epoch(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value) / (1000 if value > 1e12 else 1)


def episode_key(reset):
    # The same native window can report whole seconds in one field and milliseconds in another.
    return str(int(reset))


def when(value):
    return datetime.fromtimestamp(value).astimezone().isoformat(timespec='seconds') if value is not None else 'unknown'


# @beacon[
#   id=opc@QuotaWake,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Coalesces five-hour halts and real launch pauses by structured reset; reset+300s sends one labelled notice to the current Manager through reconnect and exact Send receipts. Its durable alarm is never session work or a close/restart hold.,
# ]
class QuotaWake:
    def __init__(self, host, clock):
        self.host, self.store, self.clock = host, host.store, clock
        self.tasks = {}

    def save(self, episode, **changes):
        # A new halt can append affected IDs while reconnect/Send yields. Never overwrite that newer evidence.
        previous = self.store.get('quota_checks', '', episode['episode_id'])
        latest = {**(previous if previous is not None else episode), **changes}
        episode.clear()
        episode.update(latest)
        if previous != episode:
            self.store.put('quota_checks', '', episode, episode['episode_id'])
            self.host.changed.set()
        return episode

    def arm(self, *, rate_limit_type, resets_at, record=None, program=None, socket_handle=None, role=None):
        """Called only for an observed halt or a real refused launch, never a quota/preflight read."""
        if not isinstance(rate_limit_type, str) or not rate_limit_type.startswith('five_hour'):
            return None
        record = record or {}
        reset = reset_epoch(resets_at)
        key = episode_key(reset) if reset is not None else 'unknown:' + str(record.get('execution_id')) + ':' + str(record.get('generation'))
        episode = self.store.get('quota_checks', '', key)
        if episode is None:
            episode = {'episode_id': key, 'rate_limit_type': 'five_hour', 'resets_at': reset,
                'due_at': reset + 300 if reset is not None else None, 'detected_at': self.clock(),
                'status': 'scheduled' if reset is not None else 'delivery_problem',
                'message_uuid': str(uuid.uuid4()), 'recipient': None, 'affected': []}
            if reset is None:
                episode['failure'] = 'structured five-hour reset unavailable; no guessed alarm'
        affected = {'execution_id': record.get('execution_id'), 'generation': record.get('generation'),
            'program': record.get('program') or program, 'socket': record.get('socket') or socket_handle,
            'role': record.get('role') or role, 'source': 'quota_halt' if record else 'launch_guard'}
        if affected not in episode['affected']:
            episode['affected'].append(affected)
        return self.save(episode, affected=episode['affected'])

    def for_record(self, record):
        halt = record.get('quota_halt') or {}
        if not str(halt.get('rate_limit_type') or '').startswith('five_hour'):
            return None
        reset = reset_epoch(halt.get('resets_at'))
        key = episode_key(reset) if reset is not None else 'unknown:' + str(record.get('execution_id')) + ':' + str(record.get('generation'))
        episode = self.store.get('quota_checks', '', key)
        if episode is None:
            return None
        return {**{k: episode.get(k) for k in ('episode_id', 'due_at', 'status', 'recipient',
                                              'message_uuid', 'failure', 'sent_at')}, 'resets_at': reset}

    def current_manager(self):
        records = {r['native_uuid']: r for r in self.store.sessions() if r.get('role') == 'Manager'}
        records.update({sid: s.record for sid, s in self.host.sessions.items() if s.record.get('role') == 'Manager'})
        def recency(r):
            return (r.get('last_input_at') or r.get('first_launched_at') or 0,
                    r.get('first_launched_at') or 0, r['native_uuid'])
        return max(records.values(), key=recency) if records else None

    def tick(self, now):
        for episode in self.store.records('quota_checks'):
            key = episode['episode_id']
            if (episode['status'] == 'sent' or episode['due_at'] is None or now < episode['due_at']
                    or now < episode.get('next_attempt_at', 0)):
                continue
            task = self.tasks.get(key)
            if task is None or task.done():
                self.tasks[key] = asyncio.create_task(self.advance(key))

    def message(self, episode):
        affected = '\n'.join(' - ' + ' · '.join(str(r[k]) for k in ('program', 'execution_id', 'socket', 'role') if r.get(k))
                             + ' (' + r['source'] + ')' for r in episode['affected'])
        return ("AUTOMATED FIVE-HOUR RECOVERY CHECK — not a new message from Dan.\n\n"
            f"Claude Max's five-hour allowance halted work or paused a launch at {when(episode['detected_at'])}. "
            f"Its structured reset was {when(episode['resets_at'])}; the check was due at {when(episode['due_at'])} "
            f"(reset + five minutes). It is now {when(self.clock())}.\nAffected:\n{affected}\n\n"
            "Read [ap:T1TNT3] now. Dan's ruling [ap:TEUN9Y] supplies standing authority to recover work paused "
            "solely for this five-hour limit at existing program authority. This is a NEW request to inspect current "
            "work, not a replay of the interrupted turn. The host has not resumed Conductors or repeated tools.\n\n"
            "Reconcile current registries, ConductorState, successors and newer rulings; leave completed work and "
            "unrelated human HALTs alone. Steer each current quota-paused Conductor once, carrying [ap:T1TNT3], "
            "to reconcile EVERY in-flight assignment, resume the same interrupted pieces and re-arm waits. Recover "
            "Manager-direct unfinished work similarly. Workers may have finished, halted, failed, kept running or "
            "already woken a Conductor; an affected session may already have received a newer input. Check, do not "
            "duplicate workers or launch predecessors. Local tool results remain in conversation/host records: use "
            "successful receipts; inspect the specific live postcondition of any uncertain mutation before repeating "
            "it, including outstanding parallel calls. Keep the existing cast/authority and give a short status.")

    def reconcile_receipt(self, episode):
        from .host import released_receipt
        recipient = episode.get('recipient')
        receipt = self.store.get('receipts', recipient[3:], episode['message_uuid']) if recipient else None
        if receipt is None:
            return False  # no durable Send admission: safe to use this SAME UUID, never a fresh message
        if receipt.get('acknowledged') or receipt.get('started') or receipt.get('completed'):
            if episode['status'] != 'sent':
                self.save(episode, status='sent', sent_at=self.clock(), failure=None)
        elif (released_receipt(receipt) or receipt.get('status') in ('uncertain', 'cancelled', 'withheld')
              or self.host.state(recipient).get('owner') == 'gone'):
            self.save(episode, status='delivery_problem', failure=(
                'Manager notice receipt is uncertain or undelivered; inspect its exact message UUID; never resent'))
        elif episode['status'] != 'sending':
            self.save(episode, status='sending', failure=None)
        return True  # any existing receipt forbids semantic replay, including accepted-but-not-written

    async def advance(self, key):
        """A nonblocking host task, outside all session settlement/recovery bookkeeping."""
        episode = self.store.get('quota_checks', '', key)
        try:
            if self.reconcile_receipt(episode):
                return
            record = self.current_manager()
            if record is None:
                raise RuntimeError('no registered Manager; alarm retained until one is available')
            sid, eid = record['native_uuid'], record['execution_id']
            record = await self.host.reconnect(execution_id=eid, generation=record['generation'])
            session = self.host.sessions.get(sid)
            if session is None or record.get('state') == 'launch_blocked':
                raise RuntimeError('Manager transport unavailable; inspect its host state')
            if not record.get('initialized') or record.get('setting_control_pending'):
                self.save(episode, status='preparing', recipient=eid, failure=None)
                return  # readiness observed on later ticks, no sleeping native turn or wait task
            current = self.current_manager()
            if current is None or current['native_uuid'] != sid:
                return  # Dan moved to another Manager during reconnect: select again before ANY Send
            episode = self.store.get('quota_checks', '', key)
            text = self.message(episode)
            self.save(episode, status='sending', recipient=eid, generation=session.generation, submitted=text, failure=None)
            # Exact UUID admission precedes stdin; even a lost reply is reconciled above, never sent as another input.
            await session.send(episode['message_uuid'], text, text, steer=True)
            self.reconcile_receipt(episode)
        except Exception as error:
            # If Send admitted anything, receipt reconciliation owns the outcome, never a second semantic Send.
            if not self.reconcile_receipt(episode):
                self.save(episode, status='delivery_problem', failure=str(error)[:300], next_attempt_at=self.clock() + 30)
