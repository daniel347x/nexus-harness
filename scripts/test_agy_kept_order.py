"""The kept order ([ap:NQ6Z23] §6 R3): body-free byte facts written with each observation, rebuilt by the backfill
without holding the loop, and the surviving range reads ``agy_reads.inputs_page`` and ``turn_reply_page`` that
replace ``Runtime.inputs`` and ``Runtime.turn_reply`` (the retired events page is not tested here).

The done-when check: on the fixtures the range reads equal frozen copies of the pin's (``f352a022``) functions,
byte for byte: ``inputs`` for every ``(seen, newest)`` pair and ``turn_reply`` for every receipt, whose native
rows come from the shared verified transcript reader.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextlib
import copy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import random
import sqlite3
from types import SimpleNamespace
from urllib.parse import quote
import uuid

import pytest

from claude_headless import agy_reads
from claude_headless.agy_delivery import canonical  # the pin's own import, for its row uuid
from claude_headless.antigravity import Runtime, host_id
from claude_headless.store import ORDER_BATCH, Store, private_dir
from claude_headless.agy_context import Transcript
from test_agy_context import source_at
from test_agy_feed import execution


# ----------------------------------------------------------------------------- frozen copies of the pin's functions

class Pin:
    """``Runtime.inputs`` and ``Runtime.turn_reply`` at the pin ``f352a022`` (identical at ``origin/main``
    ``5414c3a0``), copied verbatim except that ``turn_reply``'s native rows come from the verified file reader:
    the read each range read must equal."""

    def __init__(self, store):
        self.store = store

    def inputs(self, execution_id, seen=None, newest=None):
        """Stored accepted order; absent interval boundaries are explicitly incomplete."""
        sid = host_id(execution_id)
        if self.store.agy_get('execution', sid) is None:
            return {'complete': False, 'inputs': []}
        receipts = sorted(self.store.agy_records('receipt', sid),
                          key=lambda row: (row.get('accepted_at', 0), row['message_uuid']))
        positions = {row['message_uuid']: index for index, row in enumerate(receipts)}
        if (seen is not None and seen not in positions) or (newest is not None and newest not in positions):
            return {'complete': False, 'inputs': []}
        after = positions[seen] + 1 if seen is not None else 0
        through = positions[newest] + 1 if newest is not None else len(receipts)
        if through < after:
            return {'complete': False, 'inputs': []}
        return {'complete': True, 'inputs': [
            {'id': row['message_uuid'], 'generation': row.get('generation'), 'accepted_at': row.get('accepted_at'),
             'status': row.get('status'), 'consumed': bool(row.get('consumed')), 'completed': bool(row.get('completed')),
             'stamp': copy.deepcopy(row.get('stamp')), 'read': bool(row.get('consumed'))}
            for row in receipts[after:through]]}

    def turn_reply(self, execution_id, message_uuid=None):
        sid = host_id(execution_id)
        record = self.store.agy_get('execution', sid)
        if record is None:
            return None
        mid = message_uuid if message_uuid is not None else record.get('last_input_uuid')
        if mid is None:
            return None
        if not isinstance(mid, str) or str(uuid.UUID(mid)) != mid:
            raise ValueError('message_uuid must be a canonical UUID')
        receipt = self.store.agy_get('receipt', sid, mid)
        if receipt is None:
            return None
        generation = receipt['generation']
        start_step = receipt.get('consumption_step')
        if not receipt.get('completed') or not receipt.get('consumed') or not receipt.get('responded') or type(start_step) is not int:
            return {
                'execution_id': record['execution_id'], 'generation': generation, 'message_uuid': mid,
                'completed': False, 'status': receipt.get('status'),
                'stop_reason': (receipt.get('response') or {}).get('stopReason') if isinstance(receipt.get('response'), dict) else None,
                'consumption_step': start_step if type(start_step) is int else None,
                'end_step': None, 'text': None, 'texts': [], 'steps': [],
                'source': 'committed native PLANNER_RESPONSE rows',
            }
        receipts = sorted(
            (r for r in self.store.agy_records('receipt', sid) if r['generation'] == generation),
            key=lambda r: (r.get('accepted_at', 0), r['message_uuid']))
        positions = {r['message_uuid']: idx for idx, r in enumerate(receipts)}
        end_step = None
        pos = positions.get(mid)
        if pos is not None and pos + 1 < len(receipts):
            nxt = receipts[pos + 1]
            if type(nxt.get('consumption_step')) is int:
                end_step = nxt['consumption_step']
            elif type(nxt.get('native_before_step')) is int and nxt['native_before_step'] >= start_step:
                end_step = nxt['native_before_step'] + 1
        record_for_range = self.store.agy_get('execution', sid) or {}
        record_for_range = {**record_for_range, 'host_uuid': sid, 'generation': generation,
                            'native_session_id': receipt.get('native_session_id')
                                                 or record_for_range.get('native_session_id')}
        from claude_headless import agy_context
        native_rows = sorted(
            (entry['normalized'] for entry in agy_context.native_entries_range(self.store, record_for_range)
             if entry['generation'] == generation),
            key=lambda row: row['step_index'])
        planner_rows = [
            row for row in native_rows
            if row['type'] == 'PLANNER_RESPONSE' and row['source'] == 'MODEL' and row.get('status') == 'DONE'
            and row['step_index'] > start_step and (end_step is None or row['step_index'] < end_step)
        ]
        steps = []
        for row in planner_rows:
            texts = [text for text in row.get('content_texts', []) if isinstance(text, str) and text]
            if texts:
                steps.append({'step_index': row['step_index'], 'cursor': row['cursor'],
                              'model': row.get('model'), 'texts': texts})
        all_texts = [text for step in steps for text in step['texts']]
        final_text = '\n'.join(steps[-1]['texts']) if steps else ''
        return {
            'execution_id': record['execution_id'], 'generation': generation, 'message_uuid': mid,
            'completed': True, 'status': receipt.get('status'),
            'stop_reason': (receipt.get('response') or {}).get('stopReason') if isinstance(receipt.get('response'), dict) else None,
            'consumption_step': start_step,
            'end_step': steps[-1]['step_index'] if steps else None,
            'text': final_text, 'texts': all_texts, 'steps': steps,
            'source': 'committed native PLANNER_RESPONSE rows',
        }


class Stored:
    """The store shape the pin's functions read, over one connection (a clone, or a Store's own)."""

    def __init__(self, conn):
        self.db, self.identity = conn, agy_reads.identity(conn)

    def agy_get(self, kind, host_uuid, key=''):
        return agy_reads.get(self.db, kind, host_uuid, key)

    def agy_records(self, kind, host_uuid=None):
        return agy_reads.records(self.db, kind, host_uuid)


# --------------------------------------------------------------------------------------------- the comparison

def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=False)


ENVELOPE = ('schema_version', 'store', 'execution_id', 'host_uuid', 'generation', 'total')


def all_inputs(conn, eid, seen, newest, limit=200):
    """Every page of one inputs interval (C1's loop), concatenated."""
    listed, after, last = [], None, None
    while True:
        params = {'seen': seen, 'newest': newest, 'limit': limit, **({'after': after} if after else {})}
        page = agy_reads.answer(conn, 'inputs', execution_id=eid, **params)
        listed.extend(page['inputs'])
        last = page
        if not page['has_more']:
            break
        assert page['next_after'] and page['next_after'] != after
        after = page['next_after']
    return {'complete': last['complete'], 'inputs': listed}


def receipt_ids(conn, sid):
    return sorted(key for _rowid, _owner, key, _body in agy_reads.record_rows(conn, 'receipt', sid))


def assert_inputs_equal(conn, eid, limits=(200,)):
    pin = Pin(Stored(conn))
    mids = receipt_ids(conn, host_id(eid))
    bounds = [None, *mids, str(uuid.uuid4())]
    pairs = 0
    for seen in bounds:
        for newest in bounds:
            frozen = pin.inputs(eid, seen, newest)
            for limit in limits:
                assert dumps(all_inputs(conn, eid, seen, newest, limit)) == dumps(frozen), (seen, newest, limit)
            pairs += 1
    return pairs


def assert_turn_replies_equal(conn, eid):
    pin = Pin(Stored(conn))
    mids = receipt_ids(conn, host_id(eid))
    for mid in [None, *mids, str(uuid.uuid4())]:
        params = {} if mid is None else {'message_uuid': mid}
        assert dumps(agy_reads.answer(conn, 'turn_reply', execution_id=eid, **params)) == dumps(
            pin.turn_reply(eid, mid)), mid
    return len(mids)


def assert_reads_equal(conn, eid, *, input_limits=(200,)):
    return {'input_pairs': assert_inputs_equal(conn, eid, input_limits),
            'receipts': assert_turn_replies_equal(conn, eid)}


# ------------------------------------------------------------------------------------------------- the fixtures

def put_native(store, record, step, text, *, generation=1, native=None, kind='PLANNER_RESPONSE', source='MODEL',
               payload=None, cursor=None, created_at='2026-12-06T03:30:00Z', arrival_at=100, tools=None,
               status='DONE'):
    native = native or record['native_session_id']
    normalized = {'cursor': cursor or f'{generation}:{step}:{native[:8]}', 'step_index': step, 'type': kind,
                  'source': source, 'status': status, 'content_texts': [text] if text is not None else [],
                  'model': 'gemini-4-neon-xhigh'}
    if payload is not None:
        normalized['payload_texts'] = payload
    if tools is not None:
        normalized['tool_calls'] = tools
    entry = {'generation': generation, 'native_session_id': native, 'status': status,
             'created_at': created_at, 'arrival_at': arrival_at, 'normalized': normalized}
    store.agy_index_entries(record['host_uuid'], [entry])
    return entry


def put_receipt(store, record, *, generation=1, accepted_at=None, consumption_step=None, completed=True,
                native_before_step=None, stamp=None, mid=None, response=True):
    mid = mid or str(uuid.uuid4())
    receipt = {'backend': 'antigravity', 'execution_id': record['execution_id'], 'message_uuid': mid,
               'generation': generation, 'status': 'completed' if completed else 'written',
               'consumed': completed, 'completed': completed, 'responded': completed,
               'stamp': stamp or {'sender_kind': 'script', 'sender': 'oc_steer'}}
    if accepted_at is not None:
        receipt['accepted_at'] = accepted_at
    if consumption_step is not None:
        receipt['consumption_step'] = consumption_step
    if native_before_step is not None:
        receipt['native_before_step'] = native_before_step
    if response:
        receipt['response'] = {'stopReason': 'end_turn'}
    store.agy_put('receipt', record['host_uuid'], receipt, mid)
    return mid


def new_execution(store, **values):
    record = execution(**values)
    root = getattr(store, 'root', None)
    if root is not None:
        record.setdefault('run_dir', str(private_dir(Path(root).parent / 'runs' / record['host_uuid'])))
    store.agy_put('execution', record['host_uuid'], record)
    return record


def simple(store):
    """One generation of real transcript evidence: wrapped and typed user requests, answers, tool steps and a
    checkpoint; receipts completed, incomplete, and one with no acceptance time."""
    record = new_execution(store)
    rows = [
        {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'status': 'DONE',
         'content': '<USER_REQUEST>\nFirst request\n</USER_REQUEST>\nruntime metadata',
         'created_at': '2026-12-06T03:30:00Z'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
         'content': 'Thinking out loud', 'model': 'gemini-4-neon-xhigh',
         'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 7},
        {'step_index': 2, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'DONE',
         'content': 'tool output', 'created_at': '2026-12-06T03:30:00Z'},
        {'step_index': 3, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
         'content': 'First answer', 'model': 'gemini-4-neon-xhigh',
         'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 7},
        {'step_index': 4, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'status': 'DONE',
         'payload_texts': ['Typed', 'payload'], 'echo': {'rpc_id': 'rpc-typed'},
         'created_at': '2026-12-06T03:30:00Z'},
        {'step_index': 5, 'type': 'CHECKPOINT', 'source': 'SYSTEM', 'status': 'DONE',
         'content': 'checkpoint', 'created_at': ''},
        {'step_index': 6, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
         'content': 'Second answer ✓ — ünïcode', 'model': 'gemini-4-neon-xhigh',
         'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 7},
        {'step_index': 7, 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK', 'status': 'DONE',
         'content': 'BEGIN TOOL RESULT DATA', 'created_at': '2026-12-06T03:30:00Z'},
        {'step_index': 8, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'DONE',
         'content': 'tool step in flight', 'created_at': '2026-12-06T03:30:00Z'},
        {'step_index': 9, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
         'content': 'Third answer', 'model': 'gemini-4-neon-xhigh',
         'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 7},
    ]
    payload = source_at(store.root.parent, record, rows)
    assert Transcript(store, record).observe(payload)['ok']
    put_receipt(store, record, accepted_at=10.5, consumption_step=0)
    put_receipt(store, record, accepted_at=20.25, consumption_step=4)
    put_receipt(store, record, accepted_at=30.0, completed=False)
    put_receipt(store, record, consumption_step=7)          # no acceptance time: it sorts first, as 0
    return record


def resumed(store):
    """A resume: generation 2 re-observes steps 0..4 under new cursors (the first source keeps them), then adds its
    own; receipts in both generations, one bounded by native_before_step."""
    record = new_execution(store)
    put_native(store, record, 0, 'Hello', kind='USER_INPUT', source='USER_EXPLICIT')
    for step in range(1, 5):
        put_native(store, record, step, f'gen1 answer {step}')
    put_receipt(store, record, accepted_at=1.0, consumption_step=0)
    put_receipt(store, record, accepted_at=2.0, consumption_step=2)
    record['generation'] = 2
    store.agy_put('execution', record['host_uuid'], record)
    put_native(store, record, 0, 'Hello (replayed)', generation=2, kind='USER_INPUT', source='USER_EXPLICIT')
    for step in range(1, 5):
        put_native(store, record, step, f'gen2 replay {step}', generation=2)
    for step in range(5, 12):
        put_native(store, record, step, f'gen2 answer {step}', generation=2,
                   kind='USER_INPUT' if step in (5, 9) else 'PLANNER_RESPONSE',
                   source='USER_EXPLICIT' if step in (5, 9) else 'MODEL')
    put_receipt(store, record, generation=2, accepted_at=3.0, consumption_step=5)
    put_receipt(store, record, generation=2, accepted_at=4.0, native_before_step=8)
    put_receipt(store, record, generation=2, accepted_at=5.0, consumption_step=9)
    record['last_input_uuid'] = put_receipt(store, record, generation=2, accepted_at=6.0, completed=False)
    store.agy_put('execution', record['host_uuid'], record)
    return record


def entries_of(builder):
    """The order entries and control writes one fixture makes, captured from a throwaway store, in write order."""
    captured = []

    class Capture:
        def agy_put(self, kind, host_uuid, body, key=''):
            captured.append(('put', kind, copy.deepcopy(body), key))

        def agy_index_entries(self, host_uuid, entries):
            captured.append(('order', host_uuid, copy.deepcopy(entries), ''))
    record = builder(Capture())
    return record, captured


def shuffled(store, seed=11):
    """The resume fixture's rows written in a shuffled order: the write path marks the order owed, and the backfill's
    rebuild must reach the pin's order."""
    _, captured = entries_of(resumed)
    executions = [item for item in captured if item[0] == 'put' and item[1] == 'execution']
    rest = [item for item in captured if not (item[0] == 'put' and item[1] == 'execution')]
    random.Random(seed).shuffle(rest)
    record = executions[-1][2]
    store.agy_put('execution', record['host_uuid'], executions[0][2])
    for action, kind, body, key in rest:
        if action == 'order':
            store.agy_index_entries(kind, body)
        else:
            store.agy_put(kind, record['host_uuid'], body, key)
    store.agy_put('execution', record['host_uuid'], record)
    return record


def two_sessions(store):
    """Two native conversations, the first resumed after the second: conversation numbering by first appearance."""
    record = new_execution(store)
    a, b = record['native_session_id'], str(uuid.uuid4())
    for step in range(4):
        put_native(store, record, step, f'A{step}', native=a)
    put_receipt(store, record, accepted_at=1.0, consumption_step=0)
    record['generation'] = 2
    for step in range(3):
        put_native(store, record, step, f'B{step}', native=b, generation=2)
    put_receipt(store, record, generation=2, accepted_at=2.0, consumption_step=0)
    record['generation'] = 3
    store.agy_put('execution', record['host_uuid'], record)
    for step in range(4, 7):
        put_native(store, record, step, f'A{step} again', native=a, generation=3)
    put_receipt(store, record, generation=3, accepted_at=3.0, consumption_step=4)
    return record


FIXTURES = {'simple': simple, 'resumed': resumed, 'shuffled': shuffled, 'two_sessions': two_sessions}


# ------------------------------------------------------------------------------------------- driving the backfill

def runtime_for(store):
    runtime = Runtime(SimpleNamespace(store=store))
    runtime.card_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='test-backfill')
    return runtime


def settled(runtime):
    store = runtime.store
    return (store.order_scanned and agy_reads.pending_counts(store.db)['order_pending'] == 0 and not store.order_builds
            and not store.order_strays and runtime.order.task is None and runtime.order.host is None)


def drive(runtime, *, max_ticks=20000, watch=None):
    """Lifecycle ticks until every execution is ordered and no epoch is left to sweep; answers the tick count."""
    async def run():
        ticks = 0
        while not settled(runtime):
            ticks += 1
            assert ticks <= max_ticks, 'the backfill did not settle'
            runtime.backfill_tick()
            steps = list(runtime.store.order_steps)
            runtime.store.order_steps.clear()
            if watch is not None:
                for step in steps or [None]:
                    watch(runtime, step)
            await asyncio.sleep(0.002)
        await asyncio.gather(*runtime.card_tasks.values(), return_exceptions=True)
        return ticks
    return asyncio.run(run())


def order_rows(store, sid, epoch=None):
    epoch = agy_reads.order_state(store.db, sid)[1] if epoch is None else epoch
    return store.db.execute('SELECT ord, conversation, native_session_id, step_index, generation '
                            'FROM agy_event_order WHERE host_uuid=? AND epoch=? ORDER BY ord',
                            (sid, epoch)).fetchall()


def unorder(store, sid):
    """An execution whose current byte index is owed a rebuild: its rows exist; the flip replaces the epoch."""
    with store.batch():
        store.db.execute('UPDATE agy_backfill SET ordered=0, building_epoch=NULL WHERE host_uuid=?', (sid,))


# ---------------------------------------------------------------------------------------------------- the tests

@pytest.mark.parametrize('name', sorted(FIXTURES))
def test_range_reads_equal_the_pin_on_the_fixtures(tmp_path, name):
    store = Store(tmp_path / 'store')
    try:
        record = FIXTURES[name](store)
        runtime = runtime_for(store)
        drive(runtime)
        eid = record['execution_id']
        counts = assert_reads_equal(store.db, eid, input_limits=(1, 2, 200))
        assert counts['input_pairs'] > 0 and counts['receipts'] > 0
        # The same answers through the core's dispatch, and an unknown execution as the pin answers it.
        assert asyncio.run(runtime.dispatch('inputs', execution_id=eid)) == agy_reads.answer(
            store.db, 'inputs', execution_id=eid)
        completed = [mid for mid in receipt_ids(store.db, record['host_uuid'])
                     if type(agy_reads.get(store.db, 'receipt', record['host_uuid'], mid).get('consumption_step')) is int]
        assert asyncio.run(runtime.dispatch('turn_reply', execution_id=eid, message_uuid=completed[0])) == \
            agy_reads.answer(store.db, 'turn_reply', execution_id=eid, message_uuid=completed[0])
        unknown = 'agy-' + str(uuid.uuid4())
        assert agy_reads.answer(store.db, 'turn_reply', execution_id=unknown) is None
        assert all_inputs(store.db, unknown, None, None) == {'complete': False, 'inputs': []}
        with pytest.raises(ValueError):
            agy_reads.answer(store.db, 'turn_reply', execution_id=eid, message_uuid='not-a-uuid')
    finally:
        store.db.close()


def test_backfill_notes_schedule_calls(tmp_path):
    """The slim byte index carries no typed tool names, so a rebuilt order's schedule note is explicitly incomplete;
    an execution with no native facts keeps the complete empty note (typed calls are folded by live observation)."""
    store = Store(tmp_path / 'store')
    try:
        today = new_execution(store, native_schedules=[{'tool_call_id': 'call_17516528300269607477',
                                                         'generation': 1, 'hook_cursor': 1}])
        put_native(store, today, 0, 'please check back in 20 minutes', kind='USER_INPUT', source='USER_EXPLICIT')
        put_native(store, today, 1, 'I will schedule a checkpoint')
        put_native(store, today, 2, 'Scheduled', kind='GENERIC')
        typed = new_execution(store)
        put_native(store, typed, 0, 'please check back in 20 minutes', kind='USER_INPUT', source='USER_EXPLICIT')
        put_native(store, typed, 1, 'I will schedule a checkpoint', tools=[
            {'name': 'schedule', 'id': 'call_1', 'args': {'DurationSeconds': 1200}}, {'name': 'view_file', 'id': 'call_2'}])
        put_native(store, typed, 2, 'Scheduled', kind='GENERIC')
        put_native(store, typed, 3, 'Done', tools=[])
        empty = new_execution(store)
        for record in (today, typed, empty):
            unorder(store, record['host_uuid'])
        drive(runtime_for(store))
        notes = {name: json.loads(store.db.execute('SELECT schedule FROM agy_backfill WHERE host_uuid=?',
                                                   (record['host_uuid'],)).fetchone()[0])
                 for name, record in (('today', today), ('typed', typed), ('empty', empty))}
        assert notes == {'today': {'complete': False, 'reason': 'no typed tool name'},
                         'typed': {'complete': False, 'reason': 'no typed tool name'},
                         'empty': {'complete': True, 'calls': []}}
    finally:
        store.db.close()


def test_the_order_is_kept_in_the_index_write(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = new_execution(store)
        sid = record['host_uuid']
        assert agy_reads.order_state(store.db, sid) == (1, 1, None)  # a new execution: an empty, complete epoch 1
        before = store.commit_seq
        put_native(store, record, 0, 'Hello', kind='USER_INPUT', source='USER_EXPLICIT')
        assert store.commit_seq == before + 1  # the order row commits in its own index transaction
        for step in range(1, 4):
            put_native(store, record, step, f'answer {step}')
        rows = order_rows(store, sid)
        assert [(o, c, s, g) for o, c, _, s, g in rows] == [(i, 0, i, 1) for i in range(4)]
        # The same row again writes nothing; a resume's replay keeps the first source and marks nothing.
        version = store.agy_version()
        put_native(store, record, 3, 'answer 3')
        assert store.agy_version() == version and order_rows(store, sid) == rows
        for step in range(5):
            put_native(store, record, step, f'replay {step}', generation=2)
        rows = order_rows(store, sid)
        assert [(s, g) for _, _, _, s, g in rows] == [(0, 1), (1, 1), (2, 1), (3, 1), (4, 2)]
        assert agy_reads.order_state(store.db, sid)[0] == 1
        # A step out of today's order is appended (the current epoch keeps it) and marks the order owed.
        put_native(store, record, 9, 'step 9', generation=2)
        assert agy_reads.order_state(store.db, sid)[0] == 1
        put_native(store, record, 7, 'step 7, after step 9', generation=2)
        assert agy_reads.order_state(store.db, sid)[0] == 0
        assert [row[3] for row in order_rows(store, sid)] == [0, 1, 2, 3, 4, 9, 7]
        drive(runtime_for(store))
        assert [row[3] for row in order_rows(store, sid)] == [0, 1, 2, 3, 4, 7, 9]
        # A lower generation arriving for a held identity marks too: the first source wins after the rebuild.
        put_native(store, record, 10, 'gen 3 first', generation=3)
        put_native(store, record, 10, 'gen 2 later', generation=2)
        assert agy_reads.order_state(store.db, sid)[0] == 0
        drive(runtime_for(store))
        assert_reads_equal(store.db, record['execution_id'])
        assert [row[4] for row in order_rows(store, sid) if row[3] == 10] == [2]
        # An entry without order facts is no conversation row: the index write succeeds and the order skips it.
        rows = order_rows(store, sid)
        store.agy_index_entries(sid, [{'retained': True}])
        assert order_rows(store, sid) == rows and agy_reads.order_state(store.db, sid)[0] == 1
        unorder(store, sid)
        drive(runtime_for(store))
        assert len(order_rows(store, sid)) == len(rows)  # the pin itself could not sort such a row
    finally:
        store.db.close()


def test_a_rebuild_never_holds_the_loop(tmp_path):
    """1,234 rows written out of order: the rebuild writes its new epoch in batches of at most 500 rows across ticks
    while reads keep the old epoch; one small transaction flips it; a pager that paged under the old epoch restarts;
    the old epoch is deleted in batches."""
    store = Store(tmp_path / 'store')
    try:
        record = new_execution(store)
        sid, eid = record['host_uuid'], record['execution_id']
        steps = list(range(1234))
        random.Random(5).shuffle(steps)
        for step in steps:
            put_native(store, record, step, f'row {step}', created_at=None, arrival_at=1796600000 + step)
        assert agy_reads.order_state(store.db, sid)[0] == 0
        old_rows = order_rows(store, sid)
        assert len(old_rows) == 1234
        seen = {'building': [], 'epochs': set(), 'deleted': []}

        def watch(runtime, step):
            if step and step['kind'] == 'batch':
                seen['building'].append(step['rows'])
                # Meanwhile the current epoch stays whole and answers every order query.
                if agy_reads.order_state(store.db, sid)[1] == 1:
                    assert len(order_rows(store, sid)) == 1234
            if step and step['kind'] == 'sweep':
                seen['deleted'].append(step['rows'])
            seen['epochs'].add(agy_reads.order_state(store.db, sid)[1])
        drive(runtime_for(store), watch=watch)
        assert seen['building'] and max(seen['building']) <= ORDER_BATCH and len(seen['building']) >= 3
        assert seen['deleted'] and max(seen['deleted']) <= ORDER_BATCH and sum(seen['deleted']) == len(old_rows)
        assert seen['epochs'] == {1, 2}
        assert store.db.execute('SELECT COUNT(*) FROM agy_event_order WHERE host_uuid=? AND epoch=1',
                                (sid,)).fetchone()[0] == 0
        assert [row[3] for row in order_rows(store, sid)] == list(range(1234))
    finally:
        store.db.close()


def _plan(store, sid):
    path = store.root / 'host.sqlite3'
    with contextlib.closing(sqlite3.connect(f'file:{quote(str(path))}?mode=ro', uri=True)) as conn:
        conn.execute('BEGIN')
        return agy_reads.order_plan(conn, sid)


def _delta(store, sid, mark):
    path = store.root / 'host.sqlite3'
    with contextlib.closing(sqlite3.connect(f'file:{quote(str(path))}?mode=ro', uri=True)) as conn:
        conn.execute('BEGIN')
        return agy_reads.order_delta(conn, sid, mark)


def _rebuild(store, sid, plan):
    """One build stepped by hand until it flips or is refused; answers the states it went through."""
    states = [store.agy_order_rebuild(sid, plan=plan)]
    while states[-1] in ('building', 'delta'):
        if states[-1] == 'delta':
            states.append(store.agy_order_rebuild(sid, delta=_delta(store, sid, store.order_builds[sid].mark)))
        else:
            states.append(store.agy_order_rebuild(sid))
    return states


def test_the_flip_catches_up(tmp_path):
    """Rows written after the build's snapshot go to the current epoch; the flip takes them in canonical order,
    appends them when they all sort after the new epoch's last row (in its own transaction up to 500, in batches
    beyond), refuses and restarts when one sorts before it, and writes the schedule coverage through that mark."""
    store = Store(tmp_path / 'store')
    try:
        record = new_execution(store)
        sid, eid = record['host_uuid'], record['execution_id']
        for step in range(20):
            put_native(store, record, step, f'row {step}', tools=[] if step % 2 else None)
        unorder(store, sid)
        # (1) After the snapshot: rows that sort after it, written in reverse; the flip appends them canonically.
        plan = _plan(store, sid)
        assert store.agy_order_rebuild(sid, plan=plan) == 'building'
        for step in (24, 23, 22, 21, 20):
            put_native(store, record, step, f'late {step}', tools=[{'name': 'schedule', 'id': f'call_{step}'}])
        states = _rebuild(store, sid, None) if sid in store.order_builds else []
        assert states[-1] == 'flipped'
        assert [row[3] for row in order_rows(store, sid)] == list(range(25))
        assert json.loads(store.db.execute('SELECT schedule FROM agy_backfill WHERE host_uuid=?',
                                           (sid,)).fetchone()[0]) == {'complete': False, 'reason': 'no typed tool name'}
        assert [row[3] for row in order_rows(store, sid)] == list(range(25))
        # (2) A new row that sorts before the new epoch's last row (a lower generation's earlier step): refused.
        put_native(store, record, 30, 'generation 2 step 30', generation=2)
        unorder(store, sid)
        plan = _plan(store, sid)
        store.agy_order_rebuild(sid, plan=plan)
        put_native(store, record, 25, 'generation 1 step 25, late', generation=1)
        states = _rebuild(store, sid, None)
        assert states[-1] == 'refused' and sid not in store.order_builds
        assert _rebuild(store, sid, _plan(store, sid))[-1] == 'flipped'
        assert [row[3] for row in order_rows(store, sid)] == sorted({row[3] for row in order_rows(store, sid)})
        # (3) More than one batch arrives meanwhile: caught up in batches computed off the loop, then flipped.
        unorder(store, sid)
        plan = _plan(store, sid)
        store.agy_order_rebuild(sid, plan=plan)
        for step in range(31, 31 + ORDER_BATCH + 120):
            put_native(store, record, step, f'burst {step}', generation=2)
        states = _rebuild(store, sid, None)
        assert 'delta' in states and states[-1] == 'flipped'
        expected = {row[3] for row in order_rows(store, sid)}
        assert [row[3] for row in order_rows(store, sid)] == sorted(expected)
        assert not store.order_builds
    finally:
        store.db.close()


def test_a_crash_mid_build_restarts_it_and_sweeps_stray_epochs(tmp_path):
    root = tmp_path / 'store'
    store = Store(root)
    record = new_execution(store)
    sid, eid = record['host_uuid'], record['execution_id']
    for step in range(1300):
        put_native(store, record, 1299 - step, f'row {1299 - step}')   # reversed: the order is owed
    assert agy_reads.order_state(store.db, sid)[0] == 0
    store.agy_order_rebuild(sid, plan=_plan(store, sid))                # starts the build: its first batch
    building = agy_reads.order_state(store.db, sid)[2]
    assert building == 2 and 0 < len(order_rows(store, sid, building)) <= ORDER_BATCH
    with store.batch():                                                 # a stray epoch an older crash left
        store.db.execute("INSERT INTO agy_event_order VALUES (?,7,0,0,?,0,1,0,0,'GENERIC','MODEL','DONE')",
                         (sid, record['native_session_id']))
    store.db.close()                                                    # the host dies mid-build
    store = Store(root)
    try:
        assert agy_reads.order_state(store.db, sid) == (0, 1, 2)
        sweeps = []

        def watch(runtime, step):
            if step and step['kind'] == 'sweep':
                sweeps.append(step)
        drive(runtime_for(store), watch=watch)
        assert {step['epoch'] for step in sweeps} == {1, 2, 7}
        assert all(step['rows'] <= ORDER_BATCH for step in sweeps)
        epochs = [row[0] for row in store.db.execute(
            'SELECT DISTINCT epoch FROM agy_event_order WHERE host_uuid=?', (sid,))]
        assert epochs == [agy_reads.order_state(store.db, sid)[1]] and epochs[0] != 1
        assert agy_reads.order_state(store.db, sid)[0::2] == (1, None)
        assert len(order_rows(store, sid)) == 1300
    finally:
        store.db.close()


def test_reads_do_not_wait_for_the_first_build(tmp_path):
    """A pending kept order is health state only: inputs reads the receipt index and turn_reply the verified
    file bytes, so both answer before the backfill's flip and after it (Conductor's ruling, [ap:YBGCZ7])."""
    store = Store(tmp_path / 'store')
    try:
        record = simple(store)
        sid, eid = record['host_uuid'], record['execution_id']
        unorder(store, sid)
        completed = [mid for mid in receipt_ids(store.db, sid)
                     if type(agy_reads.get(store.db, 'receipt', sid, mid).get('consumption_step')) is int]
        assert agy_reads.pending_counts(store.db)['order_pending'] == 1
        assert all_inputs(store.db, eid, None, None) == Pin(Stored(store.db)).inputs(eid)
        assert agy_reads.answer(store.db, 'turn_reply', execution_id=eid, message_uuid=completed[0]) == \
            Pin(Stored(store.db)).turn_reply(eid, completed[0])
        drive(runtime_for(store))
        assert agy_reads.pending_counts(store.db)['order_pending'] == 0
        assert_reads_equal(store.db, eid)
    finally:
        store.db.close()


def test_the_reads_are_range_reads(tmp_path, monkeypatch):
    """No read walks an execution's receipts whole: inputs and turn_reply's end bound use agy_receipts_by_acceptance,
    and turn_reply's rows come from the verified source bytes, never a full native table scan."""
    store = Store(tmp_path / 'store')
    try:
        record = resumed(store)
        eid = record['execution_id']
        mids = receipt_ids(store.db, record['host_uuid'])
        walks, statements = [], []
        real = agy_reads.records
        monkeypatch.setattr(agy_reads, 'records', lambda conn, kind, host_uuid=None: walks.append(kind) or
                            real(conn, kind, host_uuid))
        store.db.set_trace_callback(statements.append)
        try:
            for mid in mids:
                agy_reads.answer(store.db, 'turn_reply', execution_id=eid, message_uuid=mid)
            all_inputs(store.db, eid, None, None, limit=2)
            all_inputs(store.db, eid, mids[0], mids[-1], limit=2)
        finally:
            store.db.set_trace_callback(None)
        assert walks == []
        plans = {sql: ' | '.join(row[3] for row in store.db.execute('EXPLAIN QUERY PLAN ' + sql))
                 for sql in statements if sql.lstrip().upper().startswith('SELECT')}
        for sql, plan in plans.items():
            assert 'SCAN' not in plan, (sql, plan)  # every statement searches an index or a key
        assert any('agy_receipts_by_acceptance' in plan for plan in plans.values())
    finally:
        store.db.close()


def test_runtime_reads_are_deleted_and_answer_serves_them():
    for name in ('inputs', 'turn_reply'):
        assert not hasattr(Runtime, name)
        assert name in agy_reads.OPERATIONS
