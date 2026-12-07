"""The stored state equals the pin's observing state ([ap:NQ6Z23] §6 R2, N1/N2): part 1's leg R2.

For a boundary sequence of the existing Neon fixtures (hooks, the prompt response, the bound ``context`` and the exit),
after each boundary the stored ``state`` (``agy_reads.stored_state``, once the card is published) equals what the pin's
observing ``Runtime.state`` answers on a twin store: a copy of the store at that moment, with the pin's code frozen
below. A mismatch is fixed by a missing ``reconcile_owned`` call site, never by observing in a read. The comparison
ignores what only time or the new formats add: the read clock and age, the source's ``observed_at`` and
``reconciled``, and the stored-only ``version``/``card_version`` fields; the pin's full delivery report is compared as
the bounded stored report (§5.5). The delayed-last-evidence cases are the owner-side observer's (R2-observer)."""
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
    for key in ('version', 'card_version', 'card_pending', 'context_report'):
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

    def assert_equivalent(self, boundary):
        publish_cards(self.runtime)
        stored = agy_reads.stored_state(self.store.db, self.eid)
        assert stored['card_version'] == stored['version'], boundary
        runtime, store = self.twin()
        try:
            legacy = legacy_state(runtime, self.eid)
        finally:
            store.db.close()
        mine, pin = normalized(stored), normalized(legacy)
        assert mine == pin, (boundary, sorted(key for key in set(mine) | set(pin) if mine.get(key) != pin.get(key)),
                             sorted(key for key in set(mine['context']) | set(pin['context'])
                                    if mine['context'].get(key) != pin['context'].get(key)))
        return stored


def test_stored_state_equals_the_pin_after_every_boundary(tmp_path):
    fx = Fixture(tmp_path)
    try:
        fx.hook('PreInvocation', initialNumSteps=1, invocationNum=1)
        fx.assert_equivalent('first PreInvocation')

        # A Workflowy call whose output the host retains for injection at the next invocation.
        fx.write({'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                  'content': 'synthetic retained pointer'})
        result_hook = post(tmp_path, fx.native.record, b'synthetic required source', step=1)
        asyncio.run(fx.runtime.hook(execution_id=fx.eid, generation=1, binding=fx.binding,
                                    raw=canonical(result_hook), instance_id='Fixture PostToolUse'))
        fx.assert_equivalent('PostToolUse with a retained Workflowy result')

        response = fx.hook('PreInvocation', initialNumSteps=2, invocationNum=2)
        assert response.get('injectSteps'), response
        fx.assert_equivalent('PreInvocation that injects the result')

        fx.write({'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                  'content': response['injectSteps'][0]['userMessage']}, model_row(3, input_tokens=300))
        fx.hook('Stop', fullyIdle=True, terminationReason='NO_TOOL_CALL', error='')
        fx.assert_equivalent('Stop')

        fx.native.prompt_response('rpc-1', {'id': 'rpc-1', 'result': {'stopReason': 'end_turn'}}, 99)
        fx.native.save()
        settled = fx.assert_equivalent('prompt response')
        assert settled['phase'] == 'done' and settled['delivery']['complete'], settled['reasons']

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
