"""Line C4 (contract rev 1 [ap:HHYXMF] §4; [ap:BQKQDF] items 14, 16, 40, 45-47, 54-56): the maintenance tools and the
last whole-inventory callers ask what each read needs, and read every record only where the read needs every record.

Each store is line A's random store (``test_claude_catalog_v1.build``: tombstones, records with no timestamp,
undecodable rows, every ownership shape, resident live sessions), enriched with recorded processes, settlement markers
and durability failures. NEW is that host's own dispatch with its Catalog serving (v1 and the six questions answered
from the cards, the Reader off); OLD is the same host's old path (``list_view`` over the record cache) with the
question verbs unknown, as an older host. Today's answer is today's read through OLD (``list all``, or the read's own
selection); each converted read must give it through NEW, and through OLD (the helpers' old way). No test reads
``cards``, a host process or a socket.
"""
import io
import json
import os
import random
import uuid
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_backend
import oc_claude
import oc_claude_view
import oc_search
import oc_unbog
import test_claude_catalog_v1 as base
from claude_headless import client, restart
from claude_headless.catalog import rules
from claude_headless.client import HostError, list_all

SEEDS = range(4)


def enrich(records, rng):
    """What the maintenance reads look at: a recorded process on most records, the settlement markers that block or
    stay as history, and a few never-tasked fresh generations."""
    for value in records:
        if rng.random() < 0.75:
            pid = rng.randrange(1000, 999_999)
            value.update(pid=pid, process_witness={'pid': pid, 'start_ticks': str(rng.randrange(10 ** 6)), 'boot_id': 'b'})
        for key, chance in (('stdout_eof', 0.15), ('native_retry_active', 0.08), ('background_unsettled', 0.08),
                            ('pending_escalations', 0.05), ('settings_mismatch', 0.05)):
            if rng.random() < chance:
                value[key] = ['incident'] if key == 'pending_escalations' else True
        if rng.random() < 0.15:
            value['background_tasks'] = {'t-1': {'run_id': 'r-1', 'task_type': 'local_bash'}}
        if rng.random() < 0.3:
            value.update(native_state_required=True, native_session_state=rng.choice(['idle', 'running', None]),
                         background_level_known=rng.choice([True, None]), primary_turn_open=rng.choice([True, False]))


def store(tmp_path, seed, n=90):
    host, rng, records = base.build(tmp_path, seed, n=n, enrich=enrich)
    base.residents(host, rng, records)
    return host, rng, records


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


def adapters(host, controls=None):
    """(NEW, OLD, the calls NEW saw). A control verb (interrupt, close_input) is recorded and answered as accepted, never
    run; everything else is the host's own dispatch, its errors in the wire's form."""
    seen = []

    def dispatch(method, params, old):
        if method in ('interrupt', 'close_input'):
            (controls if controls is not None else []).append((method, params))
            return {'request_id': 'fixture', 'state': 'accepted', 'status': 'input_close_queued'}
        if method == 'health':
            return {'host_pid': 4242}
        if old and method in client.QUESTIONS:
            from claude_headless.errors import UNKNOWN_METHOD
            raise HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
        try:
            return base.ask(host, method, params, old=old)
        except Exception as error:
            from claude_headless.errors import error_code
            raise HostError(f'{type(error).__name__}: {error}', code=error_code(error)) from error

    def new(method, **params):
        seen.append((method, params))
        return dispatch(method, params, False)

    def old(method, **params):
        return dispatch(method, params, True)
    return new, old, seen


def same(a, b):
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def whole(seen):
    """Every read of every record a NEW call made: v1 `list all`, or the maintenance export."""
    return ([p for m, p in seen if m == 'list' and p.get('all') is True]
            + [p for m, p in seen if m == 'inventory' and p.get('by') == 'all'])


def outcome(rows):
    """The restart's partition as comparable facts: (id, reasons) for blocking, then for historical."""
    blocking, historical = restart.partition_unsettled(rows)
    return ([(r['execution_id'], why) for r, why in blocking], [(r['execution_id'], why) for r, why in historical])


# ------------------------------------------------------------------------------------- the maintenance export

@pytest.mark.parametrize('seed', SEEDS)
def test_every_record_is_the_maintenance_export_and_equals_list_all(tmp_path, seed):
    """The restart's inspection and final guard, and unbog show: every record, every page, in id order, as today's
    `list all` gave them, asked as `inventory by all` with purpose maintenance (the Reader's bulk worker)."""
    host, _, _ = store(tmp_path, seed, n=230)
    try:
        new, old, seen = adapters(host)
        today = list_all(old, all=True)
        assert len(today) > 200
        assert same(restart.every_record(new), today) and same(restart.every_record(old), today)
        asked = [p for m, p in seen if m == 'inventory']
        assert len(asked) == 3   # 100 rows a page
        assert all(p['by'] == 'all' and p['purpose'] == 'maintenance' and p['fields'] == 'record' for p in asked)
        assert not [m for m, _ in seen if m == 'list']
    finally:
        close(host)


@pytest.mark.parametrize('seed', SEEDS)
def test_named_records_find_what_an_exact_lookup_in_every_record_finds(tmp_path, seed):
    host, rng, records = store(tmp_path, seed)
    try:
        new, old, seen = adapters(host)
        every = {row['execution_id']: row for row in list_all(old, all=True)}
        ids = [r['execution_id'] for r in rng.sample(records, 7)] + [
            'cc-nope', '', '   ', 'cc-' + str(uuid.UUID(int=rng.getrandbits(128))), records[0]['native_uuid'],
            ' ' + records[1]['execution_id'], records[2]['execution_id'].upper(), 7, None]
        want = {i: every[i] for i in ids if isinstance(i, str) and i in every}
        assert want and same(restart.named_records(new, ids), want) and same(restart.named_records(old, ids), want)
        assert restart.named_records(new, []) == {} and restart.named_records(new, ['', None]) == {}
        assert {p['by'] for m, p in seen if m == 'inventory'} == {'ids'} and not whole(seen)
    finally:
        close(host)


# ---------------------------------------------------------------------------------------- the owner-exit poll

def put(host, value):
    """One record write through the host (its card staged in the same transaction); a resident session's live copy
    moves with it, so the old path and the cards see the same record."""
    if value['native_uuid'] in host.sessions:
        host.sessions[value['native_uuid']].record = value
    host.store.put('sessions', value['native_uuid'], value)


def settle_all(host, old):
    """Every kept record's owner proved gone, nothing pending: no record can fail the owner-exit poll any more."""
    for row in list_all(old, live=True):
        put(host, {**host.store.get('sessions', row['native_uuid']), 'owner': 'gone', 'state': 'exited',
                   'pending_message_uuids': [], 'pending_recovery': None})


@pytest.mark.parametrize('seed', SEEDS)
def test_the_owner_exit_poll_answers_as_every_record_does(tmp_path, seed):
    """Step by step (closes land, processes end, a finished session is relaunched, sessions arrive), the poll over
    what it asks equals today's predicate over every record, and never reads every record."""
    host, rng, records = store(tmp_path, seed)
    try:
        new, old, seen = adapters(host)
        running = {}

        def witness(pid):
            return running.get(pid)
        for value in list_all(old, all=True):
            if value.get('process_witness') and (not restart.owner_proved_dead(value) or rng.random() < 0.1):
                running[value['pid']] = value['process_witness']   # a few the host proved dead still run
        inspected = list_all(old, all=True)
        polls = (restart.owners_exit_poll(new, inspected, witness), restart.owners_exit_poll(old, inspected, witness))

        def today():
            return all(restart.owner_proved_dead(r) and not restart.pid_witness_alive(r, witness)
                       for r in list_all(old, all=True))
        idle = [r for r in records if r['native_uuid'] not in host.sessions]
        answers = []
        for step in range(14):
            answers.append(today())
            assert polls[0]() == answers[-1] == polls[1](), step
            value = dict(host.store.get('sessions', rng.choice(idle)['native_uuid']) or {})
            move = step % 4 if step < 12 else 4
            if move == 0 and value:     # a close lands: the owner is proved gone and its process ends
                value.update(owner='gone', state='exited')
                running.pop(value.get('pid'), None)
                put(host, value)
            elif move == 1:             # a process the host already called dead ends
                running.pop(rng.choice(list(running) or [None]), None)
            elif move == 2 and value:   # a finished session is relaunched: a new process, live again
                pid = rng.randrange(10 ** 6, 2 * 10 ** 6)
                value.update(owner='host', state='ready', pid=pid, archived=None,
                             process_witness={'pid': pid, 'start_ticks': '1', 'boot_id': 'b'})
                running[pid] = value['process_witness']
                put(host, value)
            elif move == 3:             # a new session arrives, running or already over
                sid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
                pid = rng.randrange(2 * 10 ** 6, 3 * 10 ** 6)
                live = rng.random() < 0.5
                put(host, {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'role': 'worker',
                           'owner': 'host' if live else 'gone', 'state': 'ready' if live else 'exited', 'pid': pid,
                           'process_witness': {'pid': pid, 'start_ticks': '2', 'boot_id': 'b'}, 'labels': {}})
                if live:
                    running[pid] = {'pid': pid, 'start_ticks': '2', 'boot_id': 'b'}
            else:                       # everything settles: every owner proved gone, no process left
                running.clear()
                settle_all(host, old)
        assert False in answers and answers[-1] is True and not whole(seen)
        assert {m for m, _ in seen} == {'list'} and all(p.get('live') is True for _, p in seen)
    finally:
        close(host)


def test_the_one_stated_difference_is_the_final_guards_to_find(tmp_path):
    """Today's poll over every record would also wait on a record the host proved dead after the inspection while a
    new process of it still runs (the host's own proof wrong); the narrowed poll does not ask for it. The final guard,
    which reads every record, refuses on it before any signal."""
    host, rng, records = store(tmp_path, 0)
    try:
        new, old, _ = adapters(host)
        settle_all(host, old)
        running = {}
        inspected = list_all(old, all=True)
        poll = restart.owners_exit_poll(new, inspected, running.get)
        assert poll() is True
        value = dict(host.store.get('sessions', inspected[0]['native_uuid']))
        value.update(owner='gone', state='exited', pid=4_000_001,
                     process_witness={'pid': 4_000_001, 'start_ticks': '9', 'boot_id': 'b'})
        running[4_000_001] = value['process_witness']
        put(host, value)
        today = all(restart.owner_proved_dead(r) and not restart.pid_witness_alive(r, running.get)
                    for r in list_all(old, all=True))
        assert today is False and poll() is True   # the stated difference, and only it
        assert [r['native_uuid'] for r in restart.every_record(new)
                if restart.pid_witness_alive(r, running.get)] == [value['native_uuid']]   # the final guard sees it
    finally:
        close(host)


# --------------------------------------------------------------------------------------------------- oc unbog

@pytest.mark.parametrize('seed', SEEDS)
def test_unbog_reads_what_each_verb_needs_and_answers_as_today(tmp_path, seed, monkeypatch):
    host, rng, records = store(tmp_path, seed)
    try:
        sent_new, sent_old = [], []
        new, old, seen = adapters(host, sent_new)
        _, old_controls, _ = adapters(host, sent_old)
        everything = list_all(old, all=True)
        # show: every record, today's partition, today's printed page
        rows, blocking, historical = oc_unbog.snapshot(SimpleNamespace(call=new))
        assert same(rows, everything) and same(outcome(rows), outcome(everything))
        shown = []
        for call in (new, old):
            out = io.StringIO()
            with redirect_stdout(out):
                oc_unbog.show(SimpleNamespace(call=call))
            shown.append(out.getvalue())
        assert shown[0] == shown[1] and f'{len(everything)} sessions known' in shown[0]
        # watch: the live set alone gives every blocker the whole partition gives
        seen.clear()
        assert [(r['execution_id'], why) for r, why in oc_unbog.blocking_now(SimpleNamespace(call=new))] \
            == outcome(everything)[0]
        assert not whole(seen)
        # interrupt and stop-idle: only the named sessions, the same printout and the same controls sent
        ids = [r['execution_id'] for r in rng.sample(records, 3)] + ['cc-missing', ' ', '']
        seen.clear()
        printed = []
        for call in (new, old_controls):
            out = io.StringIO()
            with redirect_stdout(out):
                oc_unbog.interrupt(SimpleNamespace(call=call), ids)
                codes = [oc_unbog.stop_idle(SimpleNamespace(call=call), eid) for eid in ids]
            printed.append((out.getvalue(), codes))
        assert printed[0] == printed[1] and same(sent_new, sent_old) and len(sent_new) == 6
        assert not whole(seen) and {p['by'] for m, p in seen if m == 'inventory'} == {'ids'}
    finally:
        close(host)


# -------------------------------------------------------------------------------------------- oc search --sid

class Connected:
    """HostConnection's call shape over one adapter (an observer view's one fast attempt)."""
    socket_path = '/no-live-host/c4-fixture.sock'

    def __init__(self, call):
        self.adapter = call

    def call(self, method, wait=None, **params):
        assert wait is False
        return self.adapter(method, **params)


@pytest.mark.parametrize('seed', SEEDS)
def test_search_sid_reads_only_what_the_id_can_name_and_admits_as_today(tmp_path, seed, monkeypatch):
    host, rng, records = store(tmp_path, seed)
    real_handle = oc_claude_view.claude_handle
    try:
        new, old, seen = adapters(host)
        some = rng.choice([r for r in records if not r.get('archived')])['execution_id']
        sids = [some, some[:11], some[:16], some[:11].upper(), 'cc-' + some[3:10], some[3:], 'cc-' + some[3:11] + 'zz',
                'cc-' + str(uuid.UUID(int=rng.getrandbits(128))), None]
        for sid in sids:
            for title in (None, 'session'):
                args = SimpleNamespace(sid=sid, program=None, title=title, agent=None, since=None)
                answers = []
                for call, handle in ((old, lambda value: (None, None)), (new, real_handle)):
                    # today: the bare read whatever the sid (no handle is ever narrowed); then the converted read
                    monkeypatch.setattr(oc_claude_view, 'claude_handle', handle)
                    monkeypatch.setattr(oc_backend, 'connect', lambda _call=call, **kw: Connected(_call))
                    live = set()
                    answers.append((oc_search.claude_sessions(args, _live_ids=live), live))
                (today, every), (mine, named) = answers
                assert same(mine, today), sid
                if narrowed(sid):   # every id History's own prefix query can name is still known
                    assert named < every and {i for i in every if i.startswith(sid)} <= named, sid
                else:
                    assert named == every, sid
        asked = {p['by'] for m, p in seen if m == 'inventory'}
        assert asked == {'ids', 'prefix'}
        assert len(whole(seen)) == 2 * sum(not narrowed(sid) for sid in sids)   # only the bare cases read all
    finally:
        close(host)


def narrowed(sid):
    """`--sid cc-…` naming an exact id or 8 or more hex: the only search filter a host index answers."""
    return bool(sid and sid.startswith('cc-') and CLAUDE_HANDLE(sid) != (None, None))


CLAUDE_HANDLE = oc_claude_view.claude_handle


# ------------------------------------------------------------------------------------------------- fault_rows

def test_fault_rows_reads_none_on_an_older_host_and_unknown_on_a_host_refusal(tmp_path):
    host, rng, records = store(tmp_path, 1)
    try:
        new, old, _ = adapters(host)
        failed = next(r for r in records if r['native_uuid'] not in host.sessions)
        put(host, {**host.store.get('sessions', failed['native_uuid']), 'infrastructure_error': 'FileNotFoundError'})
        asked = []

        def older(method, **params):
            asked.append(method)
            return old(method, **params)
        assert oc_claude_view.fault_rows(older) == [] and asked == ['inventory']   # the question, then nothing read
        failures = sorted(r['execution_id'] for r in list_all(old, all=True)
                          if rules.has_fault(r) and oc_claude._seat_phase_typed(r)[0] == 'unknown')
        assert failed['execution_id'] in failures
        assert sorted(r['execution_id'] for r in oc_claude_view.fault_rows(new)) == failures

        def refusing(method, **params):
            from claude_headless.errors import QUESTION_REFUSED
            raise HostError('QuestionRefused: not a inventory page token of this question', code=QUESTION_REFUSED)
        with pytest.raises(HostError, match='refused by the host'):
            oc_claude_view.fault_rows(refusing)
        seen = oc_claude_view.inventory(Connected(refusing), faults=True)
        assert seen['ok'] is False and 'UNKNOWN' in seen['note']
        assert oc_claude_view.inventory(Connected(older), faults=True)['ok'] is True
    finally:
        close(host)
