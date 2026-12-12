"""The stored state equals the pin's observing state ([ap:NQ6Z23] §6 R2, N1/N2): part 1's leg R2.

For a boundary sequence of the existing Neon fixtures (hooks, the prompt response, the bound ``context`` and the exit),
after each boundary the stored ``state`` (``agy_reads.stored_state``, once the card is published) equals what the pin's
observing ``Runtime.state`` answers on a twin store: a copy of the store at that moment, with the pin's code frozen
below. A mismatch is fixed by a missing ``reconcile_owned`` call site, never by observing in a read. The comparison
ignores what only time or the new formats add: the read clock and age, the source's ``observed_at`` and
``reconciled``, and the stored-only ``version``/``card_version`` fields; the pin's full delivery report is compared as
the bounded stored report (§5.5). The delayed-last-evidence cases are the owner-side observer's (R2-observer).

One named exception, the Conductor's ruling on this leg ([ap:4PCTQT], beside DECISION [ap:MBACWL] item 1): a hook runs
``reconcile_owned`` where its old observe-and-reconcile pair sat, before the handling that consumes it ([ap:PPENCC]).
So the results that hook's own handling creates (PostToolUse's retained result) or batches (PreInvocation's injection)
are rechecked at the next boundary, where the pin's read rechecked them at once. At that hook only, their per-result
recheck facts (``RECHECK``) are left out of the comparison; every derived field is still compared, and at the next
boundary those facts must equal the pin's exactly, in the answer and in the stored result records."""
import asyncio
import copy
import json
import sqlite3
from types import SimpleNamespace
import uuid

from claude_headless import agy_reads
from claude_headless.agy_context import context_report
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.antigravity import Native, Runtime, host_id, work_status
from claude_headless.store import Store, private_dir
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post
from test_agy_runtime import publish_cards
from test_neon_settled_clock import mask_clock_times

RECHECK = ('observation_pending', 'observation_reason', 'proof', 'residency')


def legacy_state(runtime, execution_id):
    """A frozen copy of the pin's observing ``Runtime.state`` (2424accf), run only on a twin store."""
    sid = host_id(execution_id)
    record = runtime.store.agy_get('execution', sid)
    if record is None:
        return None
    session = runtime.sessions.get(sid)
    if session and session.last_hook_reference:
        continuity = session.transcript.observe(session.last_hook_reference)
        session.delivery.reconcile(session.transcript.rows(), continuity)
        if any(call.get('missing_hook_recorded') and not call.get('native_verified_without_post_hook')
               and call.get('native_status') == 'completed'
               for call in runtime.store.agy_records('call', sid)):
            runtime.missing_hooks(session, 0)
        session.reconcile_receipts()
        session.reconcile_background_tasks()
        record = session.record
    delivery = session.delivery if session else Delivery(runtime.store, record)
    answer = copy.deepcopy(record)
    answer.pop('system_prompt', None)
    last_mid = record.get('last_input_uuid')
    if last_mid:
        last_receipt = runtime.store.agy_get('receipt', sid, last_mid)
        if last_receipt and isinstance(last_receipt.get('result_boundary'), dict):
            answer['last_input_result_boundary'] = copy.deepcopy(last_receipt['result_boundary'])
    answer['delivery'] = delivery.report()
    projected = work_status(record, answer['delivery'])
    answer.update({key: value for key, value in projected.items()
                   if key != 'terminal_error' or 'terminal_error' in record})
    answer['pending_message_uuids'] = list(record.get('pending_inputs') or [])
    answer['context'] = context_report(runtime.store, record, delivery)
    answer['work'] = {key: record.get(key) for key in (
        'own_turn', 'tasks', 'wake_pending', 'fully_idle', 'active_response', 'owner', 'terminal_error')}
    answer['work']['pending_message_uuids'] = answer['pending_message_uuids']
    answer['work']['terminal_error'] = projected['terminal_error']
    answer['usage'] = {key: answer['context'].get(key) for key in (
        'input_tokens', 'cache_read_tokens', 'output_tokens', 'invocation', 'as_of', 'age_seconds')}
    answer['usage'].update(scope='one previous completed native invocation; not a sum or bill',
                           qualified=answer['context']['ok'],
                           native_prompt_aggregate=record.get('native_prompt_usage'))
    return answer


def normalized(state):
    """What both answers must agree on (see the module note)."""
    state = copy.deepcopy(state)
    mask_clock_times(state)  # P2 H2.2: independent observations sample different times, not different facts.
    for key in ('version', 'card_version', 'card_pending'):
        state.pop(key, None)
    if 'results' in state['delivery']:
        state['delivery'] = agy_reads._bounded(state['delivery'])
    for part in (state['context'], state['usage']):
        part.pop('age_seconds', None)
    state['context'].pop('clock', None)
    for source in (state['context'].get('source'), (state['context'].get('invocation') or {}).get('source')):
        if isinstance(source, dict):
            source.pop('observed_at', None)
            source.pop('reconciled', None)
    return state


class Fixture:
    """One process-free native session (the U8 fixture's shape) driven through its boundaries."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.store = Store(tmp_path / 'primary')
        self.binding = 'Private fixture generation binding.'
        self.mid = str(uuid.uuid4())
        record = record_at(tmp_path)
        record.update(state='ready', setup_complete=True, own_turn='running', active_response='rpc-1',
                      pending_inputs=[self.mid], last_input_uuid=self.mid, fully_idle=None, wake_pending=None,
                      final_response=None, tasks={'coverage': 'unknown', 'items': []}, socket='[ap:EQUIV]',
                      role='worker', program='[ap:PROG]', parent='cc-parent', first_launched_at=10,
                      labels={}, context_binding_hash=sha(self.binding.encode()))
        self.runtime = Runtime(SimpleNamespace(store=self.store, changed=asyncio.Event(), syncer=None))
        self.native = Native(self.runtime, record, self.binding, None)
        self.runtime.sessions[self.native.sid] = self.native
        self.rows = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                      'content': 'synthetic exact input'}]
        self.payload = source_at(tmp_path, record, self.rows)
        self.store.agy_put('receipt', record['host_uuid'], {
            'generation': 1, 'message_uuid': self.mid, 'rpc_id': 'rpc-1', 'submitted': 'synthetic exact input',
            'original': 'synthetic exact input', 'native_before_step': -1, 'accepted_at': 1.0,
            'status': 'accepted', 'responded': False}, self.mid)
        self.native.save()
        self.twins = 0
        self.owed = set()  # result ids whose recheck facts the next boundary must match exactly

    @property
    def eid(self):
        return self.native.record['execution_id']

    def write(self, *rows):
        self.rows.extend(rows)
        source_at(self.tmp_path, self.native.record, self.rows)

    def hook(self, event, **values):
        answer = asyncio.run(self.runtime.hook(
            execution_id=self.eid, generation=1, binding=self.binding,
            raw=canonical({**self.payload, 'hookEventName': event, **values}),
            instance_id=f'Fixture callback {event} {uuid.uuid4()}'))
        return json.loads(answer['response_text'])

    def keys(self, kind):
        return {row[0] for row in self.store.db.execute(
            'SELECT record_key FROM agy_records WHERE kind=? AND host_uuid=?', (kind, self.native.sid))}

    def handled_by(self, boundary):
        """Run one hook; answer the result ids its own handling created, or batched in a batch it created."""
        results, batches = self.keys('result'), self.keys('batch')
        boundary()
        handled = self.keys('result') - results
        for key in self.keys('batch') - batches:
            handled |= set(self.store.agy_get('batch', self.native.sid, key)['result_ids'])
        assert handled
        return handled

    def twin(self):
        """A copy of the primary store at this moment, with the pin's live session over it."""
        self.twins += 1
        root = private_dir(self.tmp_path / f'twin-{self.twins}')
        with sqlite3.connect(root / 'host.sqlite3') as copy_db:
            self.store.db.backup(copy_db)
        store = Store(root)
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
        twin = Native(runtime, store.agy_get('execution', self.native.sid), self.binding, None)
        twin.last_hook_reference = copy.deepcopy(self.native.last_hook_reference)
        runtime.sessions[twin.sid] = twin
        return runtime, store

    def assert_equivalent(self, boundary, handled=()):
        publish_cards(self.runtime)
        stored = agy_reads.stored_state(self.store.db, self.eid)
        assert stored['card_version'] == stored['version'], boundary
        runtime, store = self.twin()
        try:
            legacy = legacy_state(runtime, self.eid)
            # The pin's read rechecked the results the last hook handled: here the boundary has, in the store too.
            for rid in self.owed:
                mine_result, pin_result = (one.agy_get('result', self.native.sid, rid) for one in (self.store, store))
                assert {key: mine_result.get(key) for key in RECHECK} == {
                    key: pin_result.get(key) for key in RECHECK}, (boundary, rid)
        finally:
            store.db.close()
        mine, pin = normalized(stored), normalized(legacy)
        compared = {result['result_id'] for result in mine['context']['delivery']['results']}
        # Delivered facts were compared directly above; the compact view keeps only required incomplete facts.
        pending = mine['context']['delivery'].get('observation_pending')
        incomplete = {rid for rid in self.owed
                      if (self.store.agy_get('result', self.native.sid, rid) or {}).get('state') != 'delivered'
                      or pending}
        assert incomplete <= compared, (boundary, incomplete - compared)
        for answer in (mine, pin):
            for result in answer['context']['delivery']['results']:
                if result['result_id'] in handled:
                    for key in RECHECK:
                        result.pop(key, None)
        assert mine == pin, (boundary, differences(mine, pin))
        self.owed = set(handled)
        return stored


def differences(mine, pin, path=''):
    """Each leaf where the two answers differ, as ``(path, mine, pin)``."""
    if isinstance(mine, dict) and isinstance(pin, dict):
        return [found for key in sorted(set(mine) | set(pin), key=str)
                for found in differences(mine.get(key), pin.get(key), f'{path}.{key}')]
    if isinstance(mine, list) and isinstance(pin, list) and len(mine) == len(pin):
        return [found for index, (one, other) in enumerate(zip(mine, pin))
                for found in differences(one, other, f'{path}[{index}]')]
    return [] if mine == pin else [(path, mine, pin)]


def test_stored_state_equals_the_pin_after_every_boundary(tmp_path):
    fx = Fixture(tmp_path)
    try:
        # The native hook order of a launched session (test_agy_lifecycle's peer): SessionStart, then per invocation
        # PreInvocation, its rows and tool hooks, PostInvocation; Stop ends the turn.
        fx.hook('SessionStart')
        fx.assert_equivalent('SessionStart')
        fx.hook('PreInvocation', initialNumSteps=1, invocationNum=1)
        fx.assert_equivalent('first PreInvocation')

        # A Workflowy call whose output the host retains for injection at the next invocation.
        fx.write({'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                  'content': 'synthetic retained pointer'})
        result_hook = post(tmp_path, fx.native.record, b'synthetic required source', step=1)
        retained = fx.handled_by(lambda: asyncio.run(fx.runtime.hook(
            execution_id=fx.eid, generation=1, binding=fx.binding, raw=canonical(result_hook),
            instance_id='Fixture PostToolUse')))
        fx.assert_equivalent('PostToolUse with a retained Workflowy result', handled=retained)
        fx.hook('PostInvocation', initialNumSteps=1, invocationNum=1)
        fx.assert_equivalent('first PostInvocation')

        answers = []
        injected = fx.handled_by(lambda: answers.append(fx.hook('PreInvocation', initialNumSteps=2, invocationNum=2)))
        response, = answers
        assert response.get('injectSteps') and injected == retained, response
        fx.assert_equivalent('PreInvocation that injects the result', handled=injected)

        fx.write({'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                  'content': response['injectSteps'][0]['userMessage']}, model_row(3, input_tokens=300))
        fx.hook('PostInvocation', initialNumSteps=3, invocationNum=2)
        fx.assert_equivalent('second PostInvocation')
        fx.hook('Stop', fullyIdle=True, terminationReason='NO_TOOL_CALL', error='')
        fx.assert_equivalent('Stop')

        fx.native.prompt_response('rpc-1', {'id': 'rpc-1', 'result': {'stopReason': 'end_turn'}}, 99)
        fx.native.save()
        settled = fx.assert_equivalent('prompt response')
        assert settled['phase'] == 'done' and settled['delivery']['complete'], (
            settled['phase'], settled['reasons'], settled['hook_coverage'])

        asyncio.run(fx.runtime.dispatch('context', execution_id=fx.eid, generation=1, binding=fx.binding))
        fx.assert_equivalent('bound context')

        async def wait():
            return 0

        async def exit_boundary():
            drained = asyncio.get_running_loop().create_future()
            drained.set_result(None)
            fx.native.process = SimpleNamespace(wait=wait)
            fx.native.tasks = [None, drained, drained]
            await fx.native.exited()

        asyncio.run(exit_boundary())
        gone = fx.assert_equivalent('exit')
        assert gone['owner'] == 'gone'
    finally:
        fx.store.db.close()


# The delayed-last-evidence cases (R2-observer): evidence completes after the last boundary, with no boundary
# following; one owner-side observer job (the real worker process, the 10 s quiet bound overridden to 0) completes it,
# and the stored state then equals the pin's observing state on a twin.

def observe_once(fx):
    from test_agy_observer_bound import settle

    async def run():
        fx.runtime.OBSERVER_QUIET_S = 0
        try:
            return await settle(fx)
        finally:
            await fx.runtime.stop()
    outcomes = asyncio.run(run())
    assert 'applied' in outcomes, outcomes
    return outcomes


def test_delayed_last_line_is_completed_by_the_observer(tmp_path):
    fx = Fixture(tmp_path)
    try:
        fx.hook('PreInvocation', initialNumSteps=1, invocationNum=1)
        complete = model_row(1)
        rows = fx.rows + [complete]
        raw = b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in rows)
        path = fx.payload['transcriptPath']
        with open(path, 'wb') as out:
            out.write(raw[:-20])  # the last record is incomplete when the Stop hook reads it
        fx.hook('Stop', fullyIdle=True, terminationReason='NO_TOOL_CALL', error='')
        source = fx.store.agy_get('source', fx.native.sid, 1)
        assert source['pending'] and source['last_step'] == 0
        with open(path, 'wb') as out:
            out.write(raw)  # the rest is written afterwards; no boundary follows
        observe_once(fx)
        stored = fx.assert_equivalent('a last line completed after the last Stop')
        assert stored['context']['ok'] and stored['context']['occupancy'] == 120
    finally:
        fx.store.db.close()


def test_delayed_background_task_completion_is_completed_by_the_observer(tmp_path):
    from test_agy_context import background_rows
    fx = Fixture(tmp_path)
    try:
        rows = background_rows()
        native = '00000000-0000-4000-8000-000000000001'
        fx.native.record['native_session_id'] = native
        fx.native.save()
        fx.payload = source_at(tmp_path, fx.native.record, rows[:20])  # the async start is sealed, still running
        fx.native.last_hook_reference = None
        fx.hook('Stop', fullyIdle=False, terminationReason='NO_TOOL_CALL', error='')
        tasks = fx.native.record['tasks']['items']
        assert any(item['state'] == 'running' for item in tasks), tasks
        source_at(tmp_path, fx.native.record, rows)  # the task completes after the last Stop; no boundary follows
        observe_once(fx)
        stored = fx.assert_equivalent('a background task completed after the last Stop')
        assert not any(item['state'] == 'running' for item in stored['work']['tasks']['items'])
    finally:
        fx.store.db.close()
