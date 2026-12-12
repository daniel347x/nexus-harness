"""P2 H3.1: indexed hook duplicates and open-call reconciliation, without a live native process."""
import asyncio
from collections import Counter
import copy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads
from claude_headless.agy_delivery import canonical, sha, workflowy_call
from claude_headless.antigravity import Native, Runtime
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at


class HookFixture:
    def __init__(self, root, *, adopted=False):
        self.store = Store(root / 'store')
        self.binding = 'Private fixture generation binding.'
        self.record = record_at(root, generation=2)
        self.record['context_binding_hash'] = sha(self.binding.encode())
        self.runtime = Runtime(SimpleNamespace(store=self.store, syncer=None, changed=asyncio.Event()))
        self.native = Native(self.runtime, self.record, self.binding, None) if adopted else None
        if self.native:
            self.runtime.sessions[self.record['host_uuid']] = self.native
        self.store.agy_put('execution', self.sid, self.record)

    @property
    def sid(self):
        return self.record['host_uuid']

    def raw(self, number=0):
        return canonical({'hookEventName': 'SessionStart', 'conversationId': self.record['native_session_id'],
                          'fixture_number': number})

    def seed(self, raw, callback_id, *, generation=2, instance='Original response owner'):
        hook = {'callback_id': callback_id, 'generation': generation, 'instance_id': instance,
                'raw_sha256': sha(raw.encode()), 'response_text': '{"fixture": "Retained response."}',
                'state': 'observed'}
        self.store.agy_put('hook', self.sid, hook, callback_id)
        return hook

    def hook(self, raw, instance='Original response owner'):
        return asyncio.run(self.runtime.hook(
            execution_id=self.record['execution_id'], generation=2, binding=self.binding,
            raw=raw, instance_id=instance))

    def close(self):
        self.store.db.close()


def counted_reads(monkeypatch, store):
    counts = Counter()
    old_records, old_get = store.agy_records, store.agy_get

    def records(kind, sid=None):
        rows = old_records(kind, sid)
        counts['walk:' + kind] += len(rows)
        return rows

    def get(kind, sid, key=''):
        row = old_get(kind, sid, key)
        counts['get:' + kind] += row is not None
        counts['lookup:' + kind] += 1
        return row

    monkeypatch.setattr(store, 'agy_records', records)
    monkeypatch.setattr(store, 'agy_get', get)
    return counts


@pytest.mark.parametrize('size', [10, 100])
def test_duplicate_detection_decodes_no_historical_hook(tmp_path, monkeypatch, size):
    fx = HookFixture(tmp_path)
    try:
        with fx.store.batch():
            for number in range(size):
                fx.seed(fx.raw(number), f'Historical callback {number}')
        raw = fx.raw(size - 1)
        expected = fx.hook(raw)  # the one permitted migration
        record = fx.store.agy_get('execution', fx.sid)
        record['context_epoch'] += 1  # the old callback id must still win after the epoch changes
        fx.store.agy_put('execution', fx.sid, record)
        counts = counted_reads(monkeypatch, fx.store)
        assert fx.hook(raw) == expected
        print(json.dumps({'history': size, 'duplicate_reads': dict(counts)}, sort_keys=True))
        assert counts['walk:hook'] == 0
        assert counts['lookup:hook_sha'] == 1
        assert counts['get:hook'] == 1  # only the selected response, not the duplicate search
        assert fx.hook(raw, 'Another callback process') == {
            'callback_id': expected['callback_id'], 'response_text': '{}', 'duplicate_response_owner': True}
    finally:
        fx.close()


@pytest.mark.parametrize('adopted', [False, True])
def test_the_first_hook_indexes_every_generation_once(tmp_path, monkeypatch, adopted):
    fx = HookFixture(tmp_path, adopted=adopted)
    try:
        raw = fx.raw()
        fx.seed(raw, 'Earlier generation callback', generation=1)
        fx.seed(raw, 'Current generation callback')
        other = fx.seed(fx.raw(1), 'Another historical callback')
        counts = counted_reads(monkeypatch, fx.store)
        answer = fx.hook(raw)
        assert answer['callback_id'] == 'Current generation callback'
        assert counts['walk:hook'] == 3
        assert fx.store.agy_get('execution', fx.sid)['hook_index'] == 1
        if fx.native:
            assert fx.native.record['hook_index'] == 1
            fx.native.save()
        for generation, callback, fingerprint in (
                (1, 'Earlier generation callback', sha(raw.encode())),
                (2, 'Current generation callback', sha(raw.encode())),
                (2, other['callback_id'], other['raw_sha256'])):
            assert fx.store.agy_get('hook_sha', fx.sid, f'{generation}:{fingerprint}') == {'callback_id': callback}
        counts.clear()
        fx.hook(raw)
        assert counts['walk:hook'] == 0
    finally:
        fx.close()


def test_index_migration_preserves_the_first_matching_legacy_hook(tmp_path):
    fx = HookFixture(tmp_path)
    try:
        raw = fx.raw()
        fx.seed(raw, 'First matching callback')
        fx.seed(raw, 'Second matching callback')
        assert fx.hook(raw)['callback_id'] == 'First matching callback'
        assert fx.store.agy_get('hook_sha', fx.sid, '2:' + sha(raw.encode())) == {
            'callback_id': 'First matching callback'}
    finally:
        fx.close()


def test_a_new_hook_and_its_key_are_visible_in_the_same_commit(tmp_path):
    fx = HookFixture(tmp_path)
    try:
        snapshots = []

        def committed(deferred):
            with sqlite3.connect(f'file:{fx.store.root / "host.sqlite3"}?mode=ro', uri=True) as db:
                hooks = db.execute("SELECT body FROM agy_records WHERE kind='hook' AND host_uuid=?",
                                   (fx.sid,)).fetchall()
                for text, in hooks:
                    hook = json.loads(text)
                    index = agy_reads.get(db, 'hook_sha', fx.sid,
                                          f'{hook["generation"]}:{hook["raw_sha256"]}')
                    snapshots.append(index)
                    assert index == {'callback_id': hook['callback_id']}

        fx.store.sync_hook = committed
        raw = fx.raw()
        answer = fx.hook(raw)
        assert snapshots and all(snapshots)
        assert fx.store.agy_get('hook_sha', fx.sid, '2:' + sha(raw.encode())) == {
            'callback_id': answer['callback_id']}
    finally:
        fx.store.sync_hook = None
        fx.close()


def test_an_index_write_failure_rolls_back_the_new_hook(tmp_path, monkeypatch):
    fx = HookFixture(tmp_path)
    try:
        put = fx.store.agy_put

        def failed(kind, *args, **kwargs):
            if kind == 'hook_sha':
                raise OSError('Fixture index write failure.')
            return put(kind, *args, **kwargs)

        monkeypatch.setattr(fx.store, 'agy_put', failed)
        with pytest.raises(OSError, match='Fixture index write failure'):
            fx.hook(fx.raw())
        assert fx.store.agy_records('hook', fx.sid) == []
        assert fx.store.agy_records('hook_sha', fx.sid) == []
    finally:
        fx.close()


def test_a_failed_migration_keeps_the_flag_and_index_uncommitted(tmp_path, monkeypatch):
    fx = HookFixture(tmp_path, adopted=True)
    try:
        fx.seed(fx.raw(), 'First historical callback')
        fx.seed(fx.raw(1), 'Second historical callback')
        put, indexes = fx.store.agy_put, []

        def failed(kind, *args, **kwargs):
            if kind == 'hook_sha':
                indexes.append(args)
                if len(indexes) == 2:
                    raise OSError('Fixture migration failure.')
            return put(kind, *args, **kwargs)

        monkeypatch.setattr(fx.store, 'agy_put', failed)
        with pytest.raises(OSError, match='Fixture migration failure'):
            fx.hook(fx.raw())
        assert fx.store.agy_get('execution', fx.sid).get('hook_index') != 1
        assert fx.native.record.get('hook_index') != 1
        assert fx.store.agy_records('hook_sha', fx.sid) == []
    finally:
        fx.close()


def legacy_duplicate_answer(fx, raw, instance):
    """The pre-H3.1 duplicate lookup and response-owner decision, frozen for the rollback check."""
    fingerprint = sha(raw.encode())
    duplicate = next((hook for hook in fx.store.agy_records('hook', fx.sid)
                      if hook.get('raw_sha256') == fingerprint and hook.get('generation') == 2), None)
    if duplicate is None:
        return None
    key = duplicate['callback_id']
    old = fx.store.agy_get('hook', fx.sid, key)
    if old['instance_id'] == instance:
        return {'callback_id': key, 'response_text': old['response_text']}
    return {'callback_id': key, 'response_text': '{}', 'duplicate_response_owner': True}


def test_the_old_duplicate_reader_can_read_a_new_hook_after_revert(tmp_path):
    fx = HookFixture(tmp_path)
    try:
        raw = fx.raw()
        answer = fx.hook(raw)
        assert legacy_duplicate_answer(fx, raw, 'Original response owner') == answer
        assert legacy_duplicate_answer(fx, raw, 'Another callback process') == {
            'callback_id': answer['callback_id'], 'response_text': '{}', 'duplicate_response_owner': True}
        record = fx.store.agy_get('execution', fx.sid)
        assert record['hook_index'] == 1
        assert len(fx.store.agy_records('hook_sha', fx.sid)) == 1
        # The stored reader still answers the same execution; new kinds and record fields are additive.
        assert agy_reads.stored_state(fx.store.db, record['execution_id'])['execution_id'] == record['execution_id']
    finally:
        fx.close()


def workflowy_call_row(identity, **fields):
    return {'tool_call_id': identity, 'tool_name': 'mcp_workflowy_node',
            'tool_args': {'verb': 'read', 'params': {}}, 'pre_hook': True, **fields}


def view_of(fx, shadow):
    if not shadow:
        return fx.native
    from claude_headless.agy_shadow import ShadowStore, shadow_view
    store = ShadowStore(fx.store.root / 'host.sqlite3')
    return shadow_view(store, store.agy_get('execution', fx.sid), fx.native.last_hook_reference)


@pytest.mark.parametrize('size', [10, 100])
@pytest.mark.parametrize('shadow', [False, True])
def test_missing_hooks_decodes_no_closed_call_or_transcript_for_an_open_call(
        tmp_path, monkeypatch, size, shadow):
    fx = HookFixture(tmp_path, adopted=True)
    view = None
    try:
        with fx.store.batch():
            for number in range(size):
                call = workflowy_call_row(f'Closed call {number}', **(
                    {'post_hook': True} if number % 2 else {'native_verified_without_post_hook': True}))
                fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
            call = workflowy_call_row('Open call', native_status='in_progress')
            fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        fx.record['open_calls'] = ['Open call']
        fx.native.save()
        view = view_of(fx, shadow)
        counts = counted_reads(monkeypatch, view.store)
        rows_calls = []
        rows = view.transcript.rows
        monkeypatch.setattr(view.transcript, 'rows', lambda: (rows_calls.append(True), rows())[1])
        fx.runtime.missing_hooks(view, 99)
        print(json.dumps({'closed_calls': size, 'shadow': shadow, 'missing_hook_reads': dict(counts)},
                         sort_keys=True))
        assert counts['walk:call'] == 0
        assert counts['get:call'] == 1
        assert rows_calls == []
    finally:
        if shadow and view is not None:
            view.store.close()
        fx.close()


@pytest.mark.parametrize('shadow', [False, True])
def test_legacy_open_calls_are_built_once_including_acp_only_candidates(tmp_path, monkeypatch, shadow):
    fx = HookFixture(tmp_path, adopted=True)
    view = None
    try:
        for call in (workflowy_call_row('Closed call', post_hook=True),
                     workflowy_call_row('Pre-hook candidate', native_status='in_progress'),
                     workflowy_call_row('ACP-only candidate', pre_hook=False, native_status='in_progress')):
            fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        view = view_of(fx, shadow)
        counts = counted_reads(monkeypatch, view.store)
        fx.runtime.missing_hooks(view, 99)
        assert set(view.record['open_calls']) == {'Pre-hook candidate', 'ACP-only candidate'}
        assert counts['walk:call'] == 3
        counts.clear()
        fx.runtime.missing_hooks(view, 99)
        assert counts['walk:call'] == 0
        view.save()
        assert set(view.store.agy_get('execution', fx.sid)['open_calls']) == {
            'Pre-hook candidate', 'ACP-only candidate'}
        if shadow:
            assert 'open_calls' not in fx.store.agy_get('execution', fx.sid)
    finally:
        if shadow and view is not None:
            view.store.close()
        fx.close()


def test_open_calls_follow_pre_post_and_acp_boundaries(tmp_path, monkeypatch):
    fx = HookFixture(tmp_path, adopted=True)
    try:
        native = fx.native
        # Isolate the existing injector and result handling; the real call writers and hook handler still run.
        monkeypatch.setattr(native, 'invocations', SimpleNamespace(
            prepare=lambda event, raw: {'input_raw': raw},
            input=lambda invocation, capability: invocation['input_raw'],
            observe=lambda event: None))
        monkeypatch.setattr(native.delivery, 'retain', lambda *args, **kwargs: {})
        monkeypatch.setattr(fx.runtime, 'reconcile_owned', lambda view: {'ok': True})
        call = {'id': 'Hooked call', 'name': 'mcp_workflowy_node', 'args': {'verb': 'read', 'params': {}}}
        payload = {'hookEventName': 'PreToolUse', 'conversationId': fx.record['native_session_id'],
                   'toolCall': call, 'stepIdx': 7}
        asyncio.run(fx.runtime.pre_tool(native, payload, canonical(payload), {}, 1))
        assert native.record['open_calls'] == ['Hooked call']
        assert fx.store.agy_get('call', fx.sid, 'Hooked call')['native_step_index'] == 7
        fx.hook(canonical({**payload, 'hookEventName': 'PostToolUse', 'result': 'alpha'}))
        assert native.record['open_calls'] == []
        native.project({'method': 'session/update', 'params': {
            'sessionId': fx.record['native_session_id'], 'update': {
                'sessionUpdate': 'tool_call_update', 'toolCallId': 'ACP-only candidate',
                'name': call['name'], 'args': call['args'], 'status': 'failed', 'rawOutput': 'Fixture failure.'}}}, 2)
        assert native.record['open_calls'] == ['ACP-only candidate']
        rows_calls = []
        monkeypatch.setattr(native.transcript, 'rows', lambda: rows_calls.append(True) or [])
        fx.runtime.missing_hooks(native, 3)
        assert rows_calls == []
        assert fx.store.agy_get('call', fx.sid, 'ACP-only candidate')['missing_hook_recorded']
        failure = fx.store.agy_records('result', fx.sid)[0]
        assert not failure['required'] and failure['original_error']['state'] == 'error'
    finally:
        fx.close()


@pytest.mark.parametrize('size', [10, 100])
@pytest.mark.parametrize('shadow', [False, True])
def test_completed_open_call_reads_only_its_native_step_range(tmp_path, monkeypatch, size, shadow):
    fx = HookFixture(tmp_path, adopted=True)
    view = None
    try:
        rows = [model_row(step) for step in range(size)]
        output = 'Exact inline Workflowy result.'
        rows += [{'step_index': size, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                  'content': output}, model_row(size + 1)]
        reference = source_at(tmp_path, fx.record, rows)
        fx.native.last_hook_reference = reference
        fx.native.transcript.observe(reference)
        call = workflowy_call_row('Completed call', native_status='completed', native_step_index=size,
                                 native_update={'rawOutput': output})
        fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        fx.record['open_calls'] = [call['tool_call_id']]
        fx.native.save()
        # The frozen full-row verifier establishes the exact result before counting the incremental path.
        assert fx.native.delivery.verify_without_post_hook(call, fx.native.transcript.rows(), 99)
        expected = fx.native.delivery.results()[0]
        view = view_of(fx, shadow)
        counts = counted_reads(monkeypatch, view.store)
        fx.runtime.missing_hooks(view, 99)
        assert counts['walk:call'] == 0
        assert counts['walk:native'] == 0
        assert counts['get:native'] == 0  # Phase 4b proves the range from the verified file, not native bodies
        assert counts['get:source'] >= 1
        assert view.record['open_calls'] == []
        assert view.store.agy_get('call', fx.sid, call['tool_call_id'])['native_verified_without_post_hook']
        assert view.store.agy_get('result', fx.sid, expected['result_id']) == expected
    finally:
        if shadow and view is not None:
            view.store.close()
        fx.close()


def test_a_shadow_completed_call_sees_the_buffered_native_increment(tmp_path):
    fx = HookFixture(tmp_path, adopted=True)
    view = None
    try:
        reference = source_at(tmp_path, fx.record, [model_row(0)])
        fx.native.last_hook_reference = reference
        fx.native.transcript.observe(reference)
        call = workflowy_call_row('Delayed result', native_status='completed', native_step_index=1,
                                 native_update={'rawOutput': 'Exact delayed Workflowy result.'})
        fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        fx.record['open_calls'] = [call['tool_call_id']]
        fx.native.save()
        source_at(tmp_path, fx.record, [
            model_row(0), {'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                           'content': call['native_update']['rawOutput']}, model_row(2)])
        view = view_of(fx, True)
        assert view.transcript.observe(reference)['last_step'] == 2
        fx.runtime.missing_hooks(view, 99)
        assert view.store.agy_get('call', fx.sid, call['tool_call_id'])['native_verified_without_post_hook']
        assert view.record['open_calls'] == []
        assert len(view.store.agy_records('result', fx.sid)) == 1
        assert fx.store.agy_records('result', fx.sid) == []
        assert not fx.store.agy_get('call', fx.sid, call['tool_call_id']).get('native_verified_without_post_hook')
    finally:
        if view is not None:
            view.store.close()
        fx.close()


def test_reconcile_owned_does_not_decode_closed_calls(tmp_path, monkeypatch):
    fx = HookFixture(tmp_path, adopted=True)
    try:
        for number in range(100):
            call = workflowy_call_row(f'Closed call {number}', post_hook=True)
            fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        view = SimpleNamespace(
            sid=fx.sid, store=fx.store, record={**copy.deepcopy(fx.record), 'open_calls': []},
            hook_reference=None, save=lambda: None,
            transcript=SimpleNamespace(observe=lambda reference: {'ok': True}, rows=lambda: []),
            delivery=SimpleNamespace(reconcile=lambda rows, source: None))
        monkeypatch.setattr(Native, 'reconcile_receipts', lambda view: None)
        monkeypatch.setattr(Native, 'reconcile_background_tasks', lambda view: None)
        counts = counted_reads(monkeypatch, fx.store)
        fx.runtime.reconcile_owned(view)
        assert counts['walk:call'] == 0
    finally:
        fx.close()


@pytest.mark.parametrize('pending', [False, True])
def test_native_row_range_keeps_current_generation_replay_and_pending_order(tmp_path, pending):
    from claude_headless.agy_context import Transcript
    fx = HookFixture(tmp_path, adopted=True)
    try:
        reference = source_at(tmp_path, fx.record, [model_row(step) for step in range(4)])
        Transcript(fx.store, {**fx.record, 'generation': 1}).observe(reference)
        fx.native.transcript.observe(reference)
        expected = fx.native.transcript.rows()[2:]
        if pending:
            fx.store.db.execute('UPDATE agy_backfill SET ordered=0 WHERE host_uuid=?', (fx.sid,))
            fx.store.db.commit()
        assert agy_reads.native_rows_range(fx.store, fx.record, start_step=2) == expected
    finally:
        fx.close()


def legacy_missing_hooks(session, cursor):
    """The pre-H3.1 missing-hook reader, frozen for the second piece's revert check."""
    rows = session.transcript.rows()
    for call in session.store.agy_records('call', session.sid):
        native = {'name': call.get('tool_name'), 'args': call.get('tool_args')}
        if not workflowy_call(native) or call.get('post_hook') or call.get('native_verified_without_post_hook'):
            continue
        status = call.get('native_status')
        if status == 'failed':
            if not call.get('missing_hook_recorded'):
                err_text = (call.get('native_update') or {}).get('rawOutput')
                session.delivery.failure(
                    {'conversationId': session.record['native_session_id'],
                     'toolCall': {'id': call['tool_call_id'], **native}, 'is_error': True,
                     'error': err_text if isinstance(err_text, str) and err_text else None},
                    'failed Workflowy call had no PostToolUse hook; no result delivery required', cursor)
                call['missing_hook_recorded'] = True
                session.store.agy_put('call', session.sid, call, call['tool_call_id'])
        elif status == 'completed':
            if rows and session.delivery.verify_without_post_hook(
                    call, rows, cursor, existing_result_id=call.get('missing_hook_result_id')):
                call['native_verified_without_post_hook'] = True
                session.store.agy_put('call', session.sid, call, call['tool_call_id'])
            elif not call.get('missing_hook_recorded'):
                failure = session.delivery.failure(
                    {'conversationId': session.record['native_session_id'],
                     'toolCall': {'id': call['tool_call_id'], **native}},
                    'completed Workflowy call has no PostToolUse hook; whole result delivery is unverified', cursor)
                call['missing_hook_recorded'] = True
                call['missing_hook_result_id'] = failure['result_id']
                session.store.agy_put('call', session.sid, call, call['tool_call_id'])


def test_reverted_missing_hook_reader_accepts_new_call_and_result_records(tmp_path):
    fx = HookFixture(tmp_path, adopted=True)
    try:
        output = 'Exact result retained before revert.'
        reference = source_at(tmp_path, fx.record, [
            model_row(0), {'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                           'content': output}, model_row(2)])
        fx.native.transcript.observe(reference)
        call = workflowy_call_row('Revert candidate', native_status='completed', native_step_index=1,
                                 native_update={'rawOutput': output})
        fx.store.agy_put('call', fx.sid, call, call['tool_call_id'])
        fx.record['open_calls'] = [call['tool_call_id']]
        fx.runtime.missing_hooks(fx.native, 99)
        fx.native.save()
        assert fx.store.agy_get('execution', fx.sid)['open_calls'] == []
        expected = copy.deepcopy(fx.native.delivery.results())
        assert len(expected) == 1 and expected[0]['state'] == 'delivered'
        version = agy_reads.version_of(fx.store.db, fx.sid)
        legacy_missing_hooks(fx.native, 99)
        assert fx.native.delivery.results() == expected
        assert agy_reads.version_of(fx.store.db, fx.sid) == version
        assert agy_reads.stored_state(fx.store.db, fx.record['execution_id'])['open_calls'] == []
    finally:
        fx.close()
