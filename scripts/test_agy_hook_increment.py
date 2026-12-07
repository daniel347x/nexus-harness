"""P2 H3.1: indexed hook duplicates and open-call reconciliation, without a live native process."""
import asyncio
from collections import Counter
import copy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads
from claude_headless.agy_delivery import canonical, sha
from claude_headless.antigravity import Native, Runtime
from claude_headless.store import Store
from test_agy_context import record_at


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
