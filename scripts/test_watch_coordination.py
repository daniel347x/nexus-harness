"""Offline fake-clock coverage lifecycle and exact admission tests. No real watch, timer or model."""
import asyncio
from types import SimpleNamespace

import pytest

import oc_managers
from claude_headless.host import NativeSession
from claude_headless.store import Store
from claude_headless.watch_coordination import WatchCoordination, GRACE
from claude_headless import watch_coordination


def run(coro):
    return asyncio.run(coro)


class Lab:
    def __init__(self, tmp_path):
        self.now = 1000
        self.store = Store(tmp_path / 'host')
        self.host = SimpleNamespace(store=self.store, changed=asyncio.Event(), sessions={}, stopping=False)
        self.primary, self.watch, self.pages, self.calls = 'cc-primary', 'cc-watch', [], []
        self.processes = {42: {'pid': 42, 'start': 'one'}}
        self.records = {}
        self.unreadable = False
        self.inbox = None   # the inbox agent as the host's read_inbox reports it (None: unreadable, never elected)
        self.host.state = lambda eid: self.records[eid]
        async def reconnect(**params):
            if getattr(self, 'on_reconnect', None):
                self.on_reconnect()
            return self.records[params['execution_id']]
        self.host.reconnect = reconnect
        self.add('cc-primary', '300')
        self.add('cc-inbox', '299-a')
        self.add('cc-watch', '300-a')
        self.owner = WatchCoordination(self.host, lambda: self.now, self.directory, self.processes.get, self.opencode)

    def add(self, eid, number):
        record = {'execution_id': eid, 'native_uuid': eid[3:], 'generation': 1, 'role': 'Manager',
                  'owner': 'host', 'initialized': True, 'state': 'ready', 'number': number}
        self.records[eid] = record
        lock = asyncio.Lock()
        async def send(mid, submitted, original, *, steer=False, admission_check=None, stamp=None):
            assert stamp == watch_coordination.NOTICE_STAMP     # the host's own notice, stamped at the source
            async with lock:
                previous = self.store.get('receipts', eid[3:], mid)
                if previous:
                    return previous
                if admission_check and not await admission_check():
                    return None
                receipt = {'message_uuid': mid, 'submitted': submitted, 'generation': record['generation'],
                           'acknowledged': True, 'durable': True}
                self.store.put('receipts', eid[3:], receipt, mid)
                self.calls.append((eid, mid, submitted))
                if getattr(self, 'lose_reply', False):
                    raise OSError('reply lost after admission')
                return receipt
        self.host.sessions[eid[3:]] = SimpleNamespace(record=record, generation=1, send=send, command_lock=lock)

    async def directory(self):
        if self.unreadable:
            raise OSError('offline directory')
        convs = {eid: {'id': eid, 'backend': 'claude' if eid.startswith('cc-') else 'opencode',
                       'numbers': [r['number']], 'active_at': 1, 'busy': False, 'status': 'idle', 'title': ''}
                 for eid, r in self.records.items()}
        rows = [{'id': '299-a', 'kind': 'sub', 'state': 'open', 'inbox': True, 'watch': False,
                 'conversation': convs['cc-inbox'], 'page_uuid': 'inbox', 'page': '[ap:INBOX]'}]
        if self.primary:
            rows.insert(0, {'id': self.records[self.primary]['number'], 'kind': 'primary',
                            'conversation': convs[self.primary], 'state': 'current'})
        rows += [{**r, 'conversation': convs.get(r.get('cid'))} for r in self.pages]
        return {'current': self.records[self.primary]['number'] if self.primary else '300', 'sessions': rows,
                'conversations': convs, 'inbox_agent': self.inbox}

    def agent(self, session='ses_inbox', status='covering', alive=True, successor_of=None):
        """The registered inbox agent, an OpenCode quick seat (never a Manager conversation)."""
        self.inbox = {'status': status, 'session': session, 'title': 'Inbox-001', 'page': '[ap:INBX01]',
                      'reason': 'last wake 08:00 UTC', 'last_wake_at': 1.0, 'alive': alive,
                      'host': 'alive (OpenCode)' if alive else 'OpenCode unreadable', 'successor_of': successor_of}
        self.processes.setdefault(43, {'pid': 43, 'start': 'inbox'})

    async def inbox_update(self, action, conversation='ses_inbox', **kw):
        return await self.owner.update(action=action, session='inbox', conversation=conversation, generation=None,
                                       **kw)

    async def inbox_arm(self, conversation='ses_inbox', seconds=3000, checked=None):
        return await self.inbox_update('arm', conversation, timer_id='timer-' + conversation,
                                       timer={'pid': 43, 'witness': self.processes.get(43)},
                                       last_check_at=self.now if checked is None else checked,
                                       next_wake_at=self.now + seconds)

    def page(self, number='300-a', cid='cc-watch'):
        self.pages.append({'id': number, 'kind': 'sub', 'state': 'open', 'watch': True,
                           'page_uuid': 'page-' + number, 'page': '[ap:PAGE' + number + ']', 'cid': cid})

    async def update(self, action, number='300-a', **kw):
        row = next(r for r in self.pages if r['id'] == number)
        return await self.owner.update(action=action, session=number, page=row['page_uuid'],
                                       conversation=row['cid'], generation=1, **kw)

    async def arm(self, number='300-a', seconds=3000):
        return await self.update('arm', number, timer_id='timer-' + number,
                                 timer={'pid': 42, 'witness': self.processes[42]},
                                 last_check_at=self.now, next_wake_at=self.now + seconds)

    async def opencode(self, action, notice):
        if action == 'send':
            self.calls.append((notice['recipient'], notice['message_uuid'], notice['submitted']))
            self.oc_receipt = {'submitted': notice['submitted'], 'message_uuid': notice['message_uuid'], 'delivered': True}
        return getattr(self, 'oc_receipt', None)


def test_idle_with_witnessed_timer_not_just_open_page_or_idle_process(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        await lab.owner.advance()
        assert lab.owner.status()['health'] == 'stopped' and lab.calls == []
        lab.page()
        await lab.update('starting')
        assert lab.owner.status()['health'] == 'starting' and not lab.owner.status()['covering']
        await lab.arm()
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and [c[0] for c in lab.calls] == ['cc-primary']
        assert 'not a continuation' in lab.calls[0][2]
        lab.processes.clear()
        await lab.owner.advance()
        assert lab.owner.status()['health'] == 'unknown' and not lab.owner.status()['covering']
        assert len(lab.calls) == 2 and 'check programs' in lab.calls[-1][2]
        assert 'quota50.py' in lab.calls[-1][2]
    run(scenario())


def test_quiet_rearms_changed_quota_cadence_and_explicit_progress(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        revision = lab.owner.status()['revision']
        lab.now += 100
        await lab.arm(seconds=600)
        await lab.owner.advance()
        assert lab.owner.status()['revision'] == revision and len(lab.calls) == 1
        assert lab.owner.status()['next_wake_at'] == lab.now + 600
        lab.now += 600
        await lab.update('wake', timer_id='timer-300-a')
        lab.now += GRACE - 1
        await lab.update('progress')
        lab.now += GRACE - 1
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and len(lab.calls) == 1
        lab.now += 2
        await lab.owner.advance()
        assert lab.owner.status()['health'] == 'overdue' and len(lab.calls) == 2
        assert lab.owner.status()['last_check_at'] == 1100
    run(scenario())


def test_newest_never_ready_then_closed_does_not_revive_stood_down_older(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        lab.add('cc-newwatch', '300-b')
        lab.page('300-b', 'cc-newwatch')
        await lab.update('starting', '300-b')
        await lab.owner.advance()
        assert lab.owner.status()['selected'] == '300-b' and lab.owner.status()['health'] == 'starting'
        assert lab.owner.registration('300-a')['phase'] == 'superseded'
        lab.pages[-1]['state'] = 'closed'
        lab.pages[-1]['watch'] = False
        await lab.update('close', '300-b')
        await lab.owner.advance()
        assert lab.owner.status()['selected'] == '300-a' and lab.owner.status()['health'] == 'stopped'
        assert not lab.owner.status()['covering']
    run(scenario())


@pytest.mark.parametrize('ending', ['close', 'loss', 'context', 'deadline', 'generation', 'directory'])
def test_every_end_restores_primary_obligation_without_task_control(tmp_path, ending):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm(seconds=600)
        await lab.owner.advance()
        if ending == 'close':
            lab.pages[0]['state'] = 'closed'
            await lab.update('close')
        elif ending == 'context':
            await lab.update('stop')
        elif ending == 'loss':
            lab.records['cc-watch']['owner'] = 'gone'
            lab.owner.proved_loss(lab.records['cc-watch'])
        elif ending == 'deadline':
            lab.now += 600 + GRACE + 1
        elif ending == 'generation':
            lab.records['cc-watch']['generation'] = 2
        else:
            lab.unreadable = True
        await lab.owner.advance()
        assert not lab.owner.status()['covering']
        assert lab.owner.load()['obligation']['action'] == 'check_now_restore_loop'
        # No stop/kill/resume-of-watch method exists on this fake; only primary reconnect/send is possible.
        assert all(c[0] == 'cc-primary' for c in lab.calls)
        if ending == 'directory':
            lab.unreadable = False
            lab.records['cc-watch']['owner'] = 'gone'
            await lab.owner.advance()
            assert len(lab.calls) == 2
    run(scenario())


def test_no_primary_retains_notice_and_never_uses_inbox(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        lab.primary = None
        await lab.arm()
        await lab.owner.advance()
        assert not lab.calls and lab.owner.load()['obligation']['action'] == 'stand_down_own_timers'
        lab.primary = 'cc-primary'
        await lab.owner.advance()
        assert [c[0] for c in lab.calls] == ['cc-primary']
    run(scenario())


def test_lost_reply_duplicate_ticks_and_host_restart_keep_exact_receipt(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        lab.lose_reply = True
        await lab.arm()
        await lab.owner.advance()
        mid = lab.calls[0][1]
        lab.owner = WatchCoordination(lab.host, lambda: lab.now, lab.directory, lab.processes.get, lab.opencode)
        await lab.owner.advance()
        await lab.owner.advance()
        assert len(lab.calls) == 1
        notice = lab.store.records('watch_notices')[0]
        assert notice['status'] == 'sent' and notice['receipt']['message_uuid'] == mid
    run(scenario())


def test_primary_change_during_reconnect_and_after_admission(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        lab.add('cc-next', '301')
        lab.on_reconnect = lambda: setattr(lab, 'primary', 'cc-next')
        await lab.arm()
        await lab.owner.advance()
        assert lab.calls == []  # old primary not admitted
        await lab.owner.advance()
        assert [c[0] for c in lab.calls] == ['cc-next']
        old_mid = lab.calls[0][1]
        lab.on_reconnect = None
        lab.primary = 'cc-primary'
        await lab.owner.advance()
        assert [c[0] for c in lab.calls] == ['cc-next', 'cc-primary']
        assert lab.calls[-1][1] != old_mid
        assert lab.store.get('receipts', 'next', old_mid)['message_uuid'] == old_mid
    run(scenario())


def test_acknowledgment_is_action_not_transport_and_checks_current_primary_revision(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        value = lab.owner.load()
        assert not value['obligation'].get('acknowledged_by')
        assert not (await lab.owner.update(action='ack', conversation='cc-inbox', revision=value['revision']))['acknowledged']
        assert (await lab.owner.update(action='ack', conversation='cc-primary', revision=value['revision']))['acknowledged']
        await lab.arm(seconds=600)
        assert lab.owner.status()['obligation']['acknowledged_by'] == 'cc-primary'
    run(scenario())


def test_opencode_primary_uses_existing_exact_id_transport(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.add('ses_primary', '301')
        lab.primary = 'ses_primary'
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        await lab.owner.advance()
        assert len(lab.calls) == 1 and lab.calls[0][0] == 'ses_primary' and lab.calls[0][1].startswith('msg_')
        assert lab.store.records('watch_notices')[0]['status'] == 'sent'
    run(scenario())


def test_busy_primary_admission_does_not_block_coverage_observation(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        lock = lab.host.sessions['primary'].command_lock
        await lock.acquire()
        await lab.owner.advance()
        assert not lab.calls
        # While ready notice waits on this primary's private Send admission, the watch dies.
        lab.records['cc-watch']['owner'] = 'gone'
        await lab.owner.advance()
        assert lab.owner.status()['health'] == 'stopped'
        lock.release()
        await asyncio.gather(*lab.owner.deliveries.values())
        assert len(lab.calls) == 1 and 'check programs' in lab.calls[0][2]
    run(scenario())


def test_real_opencode_transport_retains_exact_id_and_body(monkeypatch, tmp_path):
    import oc_client
    lab = Lab(tmp_path)
    calls = []
    note = {'recipient': 'ses_primary', 'message_uuid': 'msg_exact', 'submitted': 'factual notice'}
    def prompt(sid, text, **kw):
        calls.append((sid, text, kw))
        return 200, {'id': kw['id'], 'payload': {'text': text}}
    monkeypatch.setattr(oc_client, 'oc_prompt', prompt)
    monkeypatch.setattr(oc_client, 'prompt_evidence', lambda sid, mid: ('delivered',
                        {'id': mid, 'type': 'user', 'content': [{'type': 'text', 'text': note['submitted']}]}))
    async def scenario():
        assert (await lab.owner.open_code('send', note))['submitted'] == note['submitted']
        receipt = await lab.owner.open_code('receipt', note)
        assert receipt['delivered'] and receipt['submitted'] == note['submitted']
    run(scenario())
    assert calls == [('ses_primary', 'factual notice', {'delivery': 'steer', 'id': 'msg_exact',
                                                        'metadata': {'stamp': watch_coordination.NOTICE_STAMP}})]


def test_sent_primary_return_and_new_generation_get_fresh_obligations(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        lab.add('cc-next', '301')
        lab.primary = 'cc-next'
        await lab.owner.advance()
        lab.primary = 'cc-primary'
        await lab.owner.advance()
        lab.records['cc-primary']['generation'] = 2
        lab.host.sessions['primary'].generation = 2
        await lab.owner.advance()
        assert [c[0] for c in lab.calls] == ['cc-primary', 'cc-next', 'cc-primary', 'cc-primary']
        assert len({c[1] for c in lab.calls}) == 4
    run(scenario())


def test_ack_while_notice_waits_prevents_duplicate_turn(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        lock = lab.host.sessions['primary'].command_lock
        await lock.acquire()
        await lab.owner.advance()
        revision = lab.owner.status()['revision']
        assert (await lab.owner.update(action='ack', conversation='cc-primary', revision=revision))['acknowledged']
        lock.release()
        await asyncio.gather(*lab.owner.deliveries.values())
        await lab.owner.advance()
        assert not lab.calls
    run(scenario())


def test_counter_seeds_from_pre_counter_state_and_notices(tmp_path):
    store = Store(tmp_path / 'host')
    store.put('watch_coverage', '', {'revision': 7}, 'state')
    store.put('watch_notices', '', {'revision': 9}, 'old')
    assert store.next_watch_revision() == 10
    assert store.next_watch_revision() == 11


def test_unavailable_directory_without_any_watch_does_not_invent_rows(tmp_path):
    lab = Lab(tmp_path)
    lab.unreadable = True
    run(lab.owner.advance())
    assert lab.store.records('watch_coverage') == []
    assert not lab.owner.status()['covering']


def test_stale_completed_check_cannot_reclaim_coverage(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        lab.now += GRACE + 1
        with pytest.raises(ValueError):
            await lab.update('arm', timer_id='stale', timer={'pid': 42, 'witness': lab.processes[42]},
                             last_check_at=1000, next_wake_at=lab.now + 600)
    run(scenario())


@pytest.mark.parametrize('status,extra,want', [
    ('accepted', {'written': False, 'released_by_reconnect': True}, 'not_delivered'),
    ('withheld', {}, 'not_delivered'),
    ('accepted', {'written': True, 'intent_cursor': 'store:1', 'released_by_operator': True}, 'uncertain'),
    ('accepted', {'generation': 2}, 'uncertain'),
])
def test_receipt_disposition_retains_exact_evidence(tmp_path, status, extra, want):
    lab = Lab(tmp_path)
    async def scenario():
        note = {'notice_id': 'n', 'recipient': 'cc-primary', 'message_uuid': 'm', 'submitted': 'notice', 'generation': 1}
        lab.store.put('receipts', 'primary', {'submitted': 'notice', 'status': status, 'generation': 1, **extra}, 'm')
        assert await lab.owner.reconcile(note)
        assert note['status'] == want
    run(scenario())


def test_proved_undelivered_attempt_replans_without_reusing_uuid(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        await lab.owner.advance()
        old = lab.store.records('watch_notices')[0]
        receipt = lab.store.get('receipts', 'primary', old['message_uuid'])
        receipt.update(acknowledged=False, status='withheld', written=False)
        lab.store.put('receipts', 'primary', receipt, old['message_uuid'])
        old['status'] = 'admitted'
        lab.owner.save('watch_notices', old['notice_id'], old)
        await lab.owner.advance()
        assert len(lab.calls) == 2 and lab.calls[0][1] != lab.calls[1][1]
        assert lab.store.get('watch_notices', '', old['notice_id'])['status'] == 'not_delivered'
    run(scenario())


def test_missing_admitted_opencode_notice_stays_uncertain_not_forever_polled(tmp_path):
    lab = Lab(tmp_path)
    note = {'notice_id': 'n', 'revision': 1, 'recipient': 'ses_primary', 'message_uuid': 'msg_old',
            'submitted': 'notice', 'status': 'admitted', 'attempted': True}
    async def scenario():
        assert await lab.owner.reconcile(note)
        assert note['status'] == 'uncertain'
    run(scenario())


def test_one_observation_plus_one_fresh_admission_directory_read(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        reads = []
        async def directory():
            reads.append(1)
            return await lab.directory()
        lab.owner.reader = directory
        await lab.owner.advance()
        assert len(reads) == 2  # periodic observation and final primary re-resolution under admission lock
    run(scenario())


def test_corrupt_state_and_stale_observation_never_cover(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.page()
        await lab.arm()
        lab.now += 121
        assert lab.owner.status()['health'] == 'unknown'
        lab.store.db.execute("UPDATE watch_coverage SET body='not json' WHERE rid='state'")
        lab.store.db.commit()
        assert not lab.owner.status()['covering']
    run(scenario())


def test_tick_is_throttled_single_task(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.owner.tick(lab.now)
        task = lab.owner.task
        lab.owner.tick(lab.now + 1)
        assert lab.owner.task is task
        await task
        lab.owner.tick(lab.now + 59)
        assert lab.owner.task is task
        lab.owner.tick(lab.now + 60)
        assert lab.owner.task is not task
        await lab.owner.task
    run(scenario())


def test_real_native_send_rechecks_coordination_after_command_lock(tmp_path):
    store = Store(tmp_path / 'host')
    async def scenario():
        lock = asyncio.Lock()
        await lock.acquire()
        session = SimpleNamespace(command_lock=lock, store=store, sid='watch-target', generation=1,
            record={'state': 'ready', 'execution_id': 'cc-watch-target', 'pending_recovery': 'r'},
            process=SimpleNamespace(returncode=None), host=SimpleNamespace(),
            pending=set(), infrastructure_error=None)
        checks = []
        async def check():
            checks.append('current primary checked under lock')
            return False
        task = asyncio.create_task(NativeSession.send(session, '00000000-0000-4000-8000-000000000001',
                                                     'notice', 'notice', steer=True, admission_check=check))
        await asyncio.sleep(0)
        assert not checks
        lock.release()
        assert await task is None and checks
        assert store.receipts('watch-target') == []
        assert session.record['pending_recovery'] == 'r'  # false admission never touches recovery machinery
    run(scenario())


# ------------------------------------------------------------------------------------ the inbox agent as the watch

def test_inbox_covers_with_completed_check_and_witnessed_timer_and_only_the_primary_is_told(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.agent()
        await lab.owner.advance()
        status = lab.owner.status()
        assert status['selected'] == 'inbox' and status['health'] == 'unknown' and not status['covering']
        assert lab.calls == []                         # an elected inbox with no check-in yet wakes nobody
        assert (await lab.inbox_arm())['registered']
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and lab.owner.status()['owner'] == 'watch'
        assert [c[0] for c in lab.calls] == ['cc-primary'] and 'inbox agent covers the check-in' in lab.calls[0][2]
        await lab.owner.advance()
        assert len(lab.calls) == 1                     # quiet healthy coverage: no primary turn
        lab.processes.pop(43)                          # its timer is gone: unproved, never covering
        await lab.owner.advance()
        assert not lab.owner.status()['covering'] and len(lab.calls) == 2
        assert 'check programs' in lab.calls[-1][2] and 'tell it to resume' in lab.calls[-1][2]
        assert all(c[0] == 'cc-primary' for c in lab.calls)   # never the inbox, never anyone else
    run(scenario())


def test_a_page_still_wins_over_the_inbox_and_a_re_elected_inbox_needs_a_fresh_check(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.agent()
        await lab.inbox_arm()
        await lab.owner.advance()
        assert lab.owner.status()['selected'] == 'inbox' and lab.owner.status()['covering']
        lab.page()                                     # Dan opens a #mgr-watch page: it is elected at once
        await lab.update('starting')
        await lab.owner.advance()
        assert lab.owner.status()['selected'] == '300-a' and not lab.owner.status()['covering']
        assert lab.owner.registration('inbox')['phase'] == 'superseded'
        refused = await lab.inbox_arm()
        assert not refused['registered'] and 'stand down' in refused['reason']
        assert not (await lab.inbox_update('wake', timer_id='timer-ses_inbox'))['registered']
        assert 'check programs' in lab.calls[-1][2]    # the primary restores its loop until the page covers
        lab.pages[0]['state'] = 'closed'
        await lab.update('close')
        lab.now += 60
        await lab.owner.advance()
        assert lab.owner.status()['selected'] == 'inbox' and lab.owner.status()['health'] == 'stopped'
        with pytest.raises(ValueError):                # the check before it stood down proves nothing now
            await lab.inbox_arm(checked=lab.now - 120)
        assert (await lab.inbox_arm())['registered']
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and all(c[0] == 'cc-primary' for c in lab.calls)
    run(scenario())


@pytest.mark.parametrize('case', ['unregistered', 'stopped', 'unknown', 'overdue', 'unreadable', 'dead',
                                  'other_session', 'no_timer', 'stale_check'])
def test_an_unproved_inbox_never_covers(tmp_path, case):
    lab = Lab(tmp_path)
    async def scenario():
        lab.agent()
        if case == 'unregistered':
            lab.inbox = None
        elif case in ('stopped', 'unknown', 'overdue'):
            lab.agent(status=case)
        elif case == 'unreadable':
            lab.agent(alive=None)
        elif case == 'dead':                           # read_inbox turns a gone session into overdue
            lab.agent(status='overdue', alive=False)
        elif case == 'no_timer':
            lab.processes.pop(43)
        try:
            answer = await lab.inbox_arm('ses_other' if case == 'other_session' else 'ses_inbox',
                                         checked=lab.now - GRACE - 1 if case == 'stale_check' else None)
        except ValueError:
            answer = {'registered': False}
        await lab.owner.advance()
        status = lab.owner.status()
        assert not status['covering'] and status['owner'] == 'primary'
        if case in ('unregistered', 'stopped', 'unknown'):
            assert not answer['registered'] and status['selected'] is None
        elif case == 'overdue':                        # elected, armed, but its batches are stuck: not covering
            assert status['selected'] == 'inbox' and status['health'] == 'overdue'
        else:
            assert not answer['registered']
        assert lab.calls == []                         # it never covered, so the primary is never woken
    run(scenario())


def test_a_covered_handoff_sends_the_primary_nothing_and_the_predecessor_cannot_stop_its_successor(tmp_path):
    lab = Lab(tmp_path)
    async def scenario():
        lab.agent('ses_a')
        await lab.inbox_arm('ses_a')
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and len(lab.calls) == 1
        lab.agent('ses_b', status='starting', successor_of='ses_a')   # inbox_agent start --successor-of ses_a
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and len(lab.calls) == 1   # the predecessor's armed check carries over
        lab.agent('ses_c', status='starting', successor_of='ses_b')     # not the one it succeeded: unproved
        await lab.owner.advance()
        assert not lab.owner.status()['covering']
        lab.agent('ses_b', status='starting', successor_of='ses_a')
        await lab.owner.advance()
        told = len(lab.calls)
        assert (await lab.inbox_arm('ses_b'))['registered']
        await lab.owner.advance()
        assert lab.owner.status()['covering'] and lab.owner.registration('inbox')['conversation'] == 'ses_b'
        assert len(lab.calls) == told                  # the successor's own arm changes nothing for the primary
        assert not (await lab.inbox_update('stop', 'ses_a'))['registered']    # never another session's timer
        assert not (await lab.inbox_update('wake', 'ses_a', timer_id='timer-ses_a'))['registered']
        assert lab.owner.status()['covering']
        assert (await lab.inbox_update('stop', 'ses_b'))['registered']       # its own stand-down
        await lab.owner.advance()
        assert not lab.owner.status()['covering'] and 'check programs' in lab.calls[-1][2]
        assert all(c[0] == 'cc-primary' for c in lab.calls)
    run(scenario())
