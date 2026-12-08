#!/usr/bin/env python3
"""native_register: one record per unknown native item, written with the event that carried it (P5 §5, V2a/V4).

Run: bash scripts/run_tests.sh scripts/test_native_register.py

The unit tests use a real Store (no Host); the site tests drive the real readers: the Claude channels reader through
`test_claude_channels.running`, the collector through `test_claude_lifecycle.setup`, and the Neon frame transaction
through a hand-built `Native.stdout` on a real store.
"""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys
import types
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_surface  # noqa: E402
from claude_headless import antigravity, host as host_module  # noqa: E402
from claude_headless.collection import collect_session  # noqa: E402
from claude_headless.native_register import EFFECTS, META_KEY, Register, _normalize  # noqa: E402
from claude_headless.store import Store  # noqa: E402
from test_claude_headless_host import teardown, until  # noqa: E402
from test_claude_lifecycle import frame, setup  # noqa: E402


def make_store(tmp_path) -> Store:
    return Store(tmp_path / 'state')


def spy(store):
    """Count every meta write without failing any; returns (calls, restore)."""
    real, calls = store.meta_set, []

    def counting(name, value, *, defer_sync=False):
        calls.append(name)
        return real(name, value, defer_sync=defer_sync)

    store.meta_set = counting

    def restore():
        store.meta_set = real

    return calls, restore


def poison(store, *, key=META_KEY, error=None):
    """Make one meta key's write raise until `restore()` is called; returns (calls, restore)."""
    real, calls = store.meta_set, []

    def failing(name, value, *, defer_sync=False):
        calls.append(name)
        if name == key:
            raise (error or sqlite3.OperationalError('fixture register cut'))
        return real(name, value, defer_sync=defer_sync)

    store.meta_set = failing

    def restore():
        store.meta_set = real

    return calls, restore


# --------------------------------------------------------------------------------------- the register itself

def test_a_repeat_of_a_confirmed_key_writes_nothing(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    calls, restore = spy(store)
    try:
        register.observe('claude', 'frame_type', 'future_type', effect='holds_settlement', session='cc-1')
        assert calls == [META_KEY]  # the first sight is its own transaction and confirms at once
        calls.clear()
        for _ in range(100):
            register.observe('claude', 'frame_type', 'future_type', effect='holds_settlement', session='cc-1')
        assert calls == []
    finally:
        restore()
    [record] = register.health()['unknown']
    assert record['count'] == 101 and record['effect'] == 'holds_settlement'
    assert record['first_session'] == 'cc-1'
    store.db.close()


def test_a_rolled_back_first_sight_is_written_again_by_the_next_committing_sight(tmp_path):
    """No event may commit before its name's record: a rolled-back sight is repeated in the next transaction."""
    store = make_store(tmp_path)
    register = Register(store)
    with pytest.raises(sqlite3.OperationalError):
        with store.batch():
            register.observe('claude', 'frame_type', 'future_type', effect='holds_settlement', session='cc-1')
            throw = sqlite3.OperationalError('fixture frame commit cut')
            store.db.execute("INSERT OR REPLACE INTO meta VALUES ('fixture-event-marker','1')")
            raise throw
    assert store.meta_get(META_KEY) is None  # the first sight's record went with its transaction
    assert store.meta_get('fixture-event-marker') is None
    with store.batch():
        register.observe('claude', 'frame_type', 'future_type', effect='holds_settlement', session='cc-2')
        store.db.execute("INSERT OR REPLACE INTO meta VALUES ('fixture-event-marker','1')")
    # A real host exit before any tick: a new Register on the same file serves the record.
    store.db.close()
    reopened = make_store(tmp_path)
    loaded = Register(reopened)
    [record] = loaded.health()['unknown']
    assert record['key'] == 'claude/frame_type/future_type' and record['count'] == 0
    assert reopened.meta_get('fixture-event-marker') == 1
    reopened.db.close()


def test_a_first_sight_with_no_transaction_open_confirms_at_once(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    register.observe('antigravity', 'hook_event', 'FutureEvent', effect='refused', session='neon-1')
    store.db.close()
    reopened = make_store(tmp_path)
    [record] = Register(reopened).health()['unknown']
    assert record['name'] == 'FutureEvent' and record['effect'] == 'refused'
    reopened.db.close()


def test_normalization_stores_every_value_and_reloads(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    values = ['bad\ud800key', 'a\x00b', 'x' * 10_000, {'x': 1}, [1, 2], 7, None]
    for index, value in enumerate(values):
        register.observe('claude', 'system_subtype', value, effect='refuses_collection', session=f'cc-{index}')
    records = store.meta_get(META_KEY)['records']
    assert len(records) == len(values)
    names = sorted(record['name'] for record in register.health()['unknown'])
    assert 'bad\\ud800key' in names            # a lone surrogate is written as its escape, never at the bind
    assert 'a\x00b' in names                   # a NUL stays storable
    long_name = next(name for name in names if name.endswith('…'))
    assert len(long_name) == 200 and long_name.startswith('x' * 199)
    assert {'{"x":1}', '[1,2]', '7', 'null'} == {name for name in names if not name.startswith('x')} - \
        {'bad\\ud800key', 'a\x00b'}
    # A new host loads every one of them.
    store.db.close()
    reopened = make_store(tmp_path)
    assert {record['name'] for record in Register(reopened).health()['unknown']} == set(names)
    reopened.db.close()


def test_an_invalid_effect_raises_and_writes_nothing(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    with pytest.raises(ValueError):
        register.observe('claude', 'frame_type', 'future_type', effect='maybe')
    assert store.meta_get(META_KEY) is None and register.health()['unknown'] == []
    store.db.close()


def test_the_load_drops_what_the_loaded_inventory_knows_and_clears_overflow(tmp_path):
    store = make_store(tmp_path)
    store.meta_set(META_KEY, {'records': {
        'claude/system_subtype/init': {'first_at': 1.0, 'first_session': 'cc-1', 'versions': [], 'effect': 'refuses_collection'},
        'claude/system_subtype/plan_updated': {'first_at': 2.0, 'first_session': 'cc-2',
                                               'versions': ['2.1.340'], 'effect': 'refuses_collection'},
    }, 'overflow': {'count': 3}})
    register = Register(store)
    [record] = register.health()['unknown']
    assert record['key'] == 'claude/system_subtype/plan_updated'
    assert register.health()['overflow'] == {'count': 0}  # below the cap after the review: overflow closed
    stored = store.meta_get(META_KEY)
    assert list(stored['records']) == ['claude/system_subtype/plan_updated'] and stored['overflow']['count'] == 0
    store.db.close()


def test_the_257th_key_evicts_the_oldest_and_survives_a_restart(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    register.observe('claude', 'frame_type', 'oldest', effect='holds_settlement')
    register._records['claude/frame_type/oldest']['last_at'] = 0.0  # the one seen longest ago
    for index in range(255):
        register.observe('claude', 'tool', f'TOOL_{index}', effect='recorded')
    assert len(register.health()['unknown']) == 256 and register.health()['overflow']['count'] == 0
    register.observe('claude', 'tool', 'TOOL_255', effect='recorded')  # the 257th
    health = register.health()
    assert len(health['unknown']) == 256 and health['overflow'] == {'count': 1}
    assert 'claude/frame_type/oldest' not in {record['key'] for record in health['unknown']}
    assert 'claude/tool/TOOL_255' in {record['key'] for record in health['unknown']}
    store.db.close()
    reopened = make_store(tmp_path)
    assert Register(reopened).health()['overflow'] == {'count': 1}


def test_flush_writes_an_unconfirmed_record_and_retries_after_a_failure(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    with pytest.raises(sqlite3.OperationalError):
        with store.batch():
            register.observe('claude', 'frame_type', 'future_type', effect='holds_settlement')
            raise sqlite3.OperationalError('fixture frame commit cut')
    assert not register._records['claude/frame_type/future_type']['confirmed']
    calls, restore = poison(store, error=sqlite3.OperationalError('fixture flush cut'))
    try:
        register.flush()  # a failing flush is caught and left for the next tick
        assert not register._records['claude/frame_type/future_type']['confirmed']
        assert calls == [META_KEY]
        restore()
        register.flush()
        assert register._records['claude/frame_type/future_type']['confirmed']
        assert store.meta_get(META_KEY)['records']
    finally:
        restore()
    store.db.close()


def test_health_is_sorted_from_memory_with_the_exact_fields(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    register.observe('claude', 'system_subtype', 'zeta', effect='refuses_collection', session='cc-1', version='2.1.337')
    register.observe('claude', 'frame_type', 'alpha', effect='holds_settlement', session='cc-2')
    health = register.health()
    assert health['inventory'] == native_surface.revision()
    assert [record['key'] for record in health['unknown']] == ['claude/frame_type/alpha', 'claude/system_subtype/zeta']
    assert set(health['unknown'][1]) == {'key', 'runtime', 'surface', 'name', 'effect', 'first_at', 'last_at',
                                         'count', 'first_session', 'versions'}
    assert health['overflow'] == {'count': 0}
    # Served from memory: no store read at all.
    store.db.close()


# ------------------------------------------------------------------------------ the Claude frame and project sites

def test_the_frame_site_records_once_across_two_sessions_and_repeats(tmp_path):
    async def run():
        host, serving, session, _clock = await setup(tmp_path)
        try:
            row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model='haiku',
                                    effort='low', system_prompt='fixture', role='Manager')
            second = host.sessions[row['native_uuid']]
            await until(lambda: second.record.get('native_session_state') == 'idle'
                        and second.record.get('background_level_known'))
            for target in (session, second):
                frame(target, {'type': 'future_frame_type', 'payload': 1})
            for _ in range(100):
                frame(session, {'type': 'future_frame_type', 'payload': 2})
            [record] = host.native_register.health()['unknown']
            assert record['key'] == 'claude/frame_type/future_frame_type'
            assert record['effect'] == 'holds_settlement' and record['count'] == 102
            assert record['first_session'] in (session.sid, second.sid)
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def test_object_typed_frames_and_subtypes_are_recorded_once_under_their_stored_strings(tmp_path):
    async def run():
        host, serving, session, clock = await setup(tmp_path)
        try:
            frame(session, {'type': {'y': 2}})
            assert session.record['protocol_attention'] is True  # unknown_frame, exactly as today
            frame(session, {'type': 'system', 'subtype': {'x': 1}})
            keys = [record['key'] for record in host.native_register.health()['unknown']]
            assert keys == ['claude/frame_type/{"y":2}', 'claude/system_subtype/{\'x\': 1}']
            # The collector's site reads the stored string and adds no second key for it.
            clock.value += 10000
            assert not await collect_session(host, session)
            assert [record['key'] for record in host.native_register.health()['unknown']] == keys
            assert session.process.returncode is None  # neither read rolled back
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def test_an_injected_register_error_inside_a_claude_read_keeps_no_event_and_recovers(tmp_path):
    """A store error on the register write fails the whole read: no event, `infrastructure_error`, then a replay."""
    from test_claude_channels import events, emit, line, running

    async def scenario():
        async with running(tmp_path) as (host, session):
            from claude_headless import channels
            before_offset = channels.stream_end(host.store, session.sid, 1, 'stdout')
            calls, restore = poison(host.store)
            raw = line({'type': 'future_frame_type', 'payload': 'register cut'})
            try:
                await emit(session, raw, reply=False)
                await until(lambda: bool(session.infrastructure_error))
            finally:
                restore()
            assert calls.count(META_KEY) >= 1
            # The read committed nothing: no event for the frame, and its bytes are not past the checkpoint.
            assert not events(session, 'unknown_frame')
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == before_offset
            assert 'claude/frame_type/future_frame_type' not in (
                (host.store.meta_get(META_KEY) or {}).get('records') or {})
            session.clear_infrastructure_error('fixture store works again')
            await until(lambda: events(session, 'unknown_frame'))
            [row] = events(session, 'unknown_frame')
            assert row['length'] == len(raw)
            records = {record['key']: record for record in host.native_register.health()['unknown']}
            assert records['claude/frame_type/future_frame_type']['effect'] == 'holds_settlement'
    asyncio.run(scenario())


def test_the_launch_site_records_each_dropped_runtime_name(tmp_path):
    async def run():
        host, serving, session, _clock = await setup(tmp_path, launch_environment={
            'WORKFLOWY_MCP_BEARER': 'inert-test-bearer',
            'CLAUDE_CODE_FUTURE_X': '1', 'ANTIGRAVITY_Y': '1', 'FOO_SESSION_TOKEN': 'kept'})
        try:
            assert 'CLAUDE_CODE_FUTURE_X' in session.record['launch']['removed_env_names']
            records = {record['key']: record for record in host.native_register.health()['unknown']}
            assert records['claude/env/CLAUDE_CODE_FUTURE_X']['effect'] == 'dropped'
            assert records['antigravity/env/ANTIGRAVITY_Y']['effect'] == 'dropped'
            assert 'claude/env/FOO_SESSION_TOKEN' not in records  # not in a runtime's namespace: kept
            assert records['claude/env/CLAUDE_CODE_FUTURE_X']['versions'] == []  # stamped after initialize
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def test_the_collector_records_stored_unreviewed_names_with_no_new_frame(tmp_path):
    async def run():
        host, serving, session, clock = await setup(tmp_path)
        try:
            session.record['launch']['collector_envelope'] = {
                'eligible': False,
                'reasons': ['unknown_env_names: CLAUDE_CODE_FUTURE_FEATURE'],
                'facts': {'unknown_env_names': ['CLAUDE_CODE_FUTURE_FEATURE']}}
            session.record['unknown_system_subtypes'] = ['some_future_notice']
            clock.value += 10000
            # The collector's own tick is where steps 3 and 4 live: it judges resident records, not frames.
            host.collector.note(session.record['execution_id'])
            host.collector.tick()
            records = {record['key']: record for record in host.native_register.health()['unknown']}
            assert records['claude/profile_env/CLAUDE_CODE_FUTURE_FEATURE']['effect'] == 'recorded'
            assert records['claude/system_subtype/some_future_notice']['effect'] == 'refuses_collection'
            # A stored record the inventory now knows is collected: the refusal is judged against today's inventory.
            from claude_headless.catalog import rules
            reviewed = {'generation': session.record['generation'],
                        'launch': session.record['launch'],
                        'native_effective_settings': {
                            'autoCompactEnabled': False, 'idleCompaction': False, 'autoMemoryEnabled': False,
                            'fastMode': False, 'env': {'DISABLE_CRON': '1',
                                                       'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1'}},
                        'native_effective_settings_generation': session.record['generation'],
                        'unknown_system_subtypes': ['status']}
            assert rules.collection_refusal(reviewed) is None  # a known subtype refuses nothing
            reviewed['unknown_system_subtypes'] = ['some_future_notice']
            assert rules.collection_refusal(reviewed)['code'] == 'unknown_subtype'
        finally:
            await teardown(host, serving)
    asyncio.run(run())


# ------------------------------------------------------------------------------------ the Neon frame transaction

def _neon_native(store, register, tmp_path):
    """A hand-built live Native on a real store: exactly what `Native.stdout` touches, and nothing else."""
    changed = asyncio.Event()
    host = types.SimpleNamespace(store=store, native_register=register, changed=changed,
                                 monotonic=lambda: 1.0, collector=None, syncer=None)
    runtime = types.SimpleNamespace(host=host, store=store)
    run_dir = tmp_path / 'neon'
    run_dir.mkdir()
    record = {'host_uuid': 'neon-fixture', 'execution_id': 'neon-fixture', 'generation': 1,
              'run_dir': str(run_dir), 'acp_offsets': {'stdout': 0}, 'items': [], 'state': 'ready',
              'binary_version': '1.5.26'}
    store.agy_put('execution', 'neon-fixture', record)
    native = antigravity.Native(runtime, record, 'fixture-binding', None)
    (run_dir / 'stdout.bin').write_bytes(b'')

    class Reader:
        def __init__(self, data):
            self.data, self.path, self.offset, self.checkpoint = data, run_dir / 'stdout.bin', 0, 0
            self.revision = 0
            self.fd = os.open(self.path, os.O_RDONLY)  # the channel file's own descriptor: the sync is real

        async def read(self, size):
            data, self.data = self.data, b''
            self.offset += len(data)
            return data

        def retained(self):
            return self.offset - len(self.data)

    class Process:
        def __init__(self, data):
            self.stdout, self.paused = Reader(data), False

        def pause(self):
            self.paused = True

    return native, Process


def test_the_neon_frame_transaction_stores_neither_and_pauses_with_durability_unknown(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    native, Process = _neon_native(store, register, tmp_path)
    calls, restore = poison(store)
    try:
        frame_line = json.dumps({'jsonrpc': '2.0', 'method': 'session/update',
                                 'params': {'sessionId': None,
                                            'update': {'sessionUpdate': 'future_kind'}}}) + '\n'
        native.process = Process(frame_line.encode())
        native.on_channels = True
        native.catchup = {name: asyncio.Event() for name in ('stdout', 'stderr')}
        native.backlog = {'stdout': 0, 'stderr': 0}
        asyncio.run(native.stdout())
    finally:
        restore()
    assert calls.count(META_KEY) >= 1
    assert native.record.get('durability') == 'unknown' and native.process.paused is True
    # The durable object never appeared: the frame's transaction rolled back with the register write in it. The
    # record exists in memory only, unconfirmed, for the next tick's flush to retry (the observable design).
    assert store.meta_get(META_KEY) is None
    [record] = register._records.values()
    assert record['key'] == 'antigravity/session_update/future_kind' and record['confirmed'] is False
    # The ACP frame event went with the same transaction: nothing of the read committed.
    assert store.db.execute("SELECT count(*) FROM agy_events WHERE host_uuid='neon-fixture'").fetchone()[0] == 0


def test_the_neon_frame_transaction_records_the_kind_once_when_the_write_succeeds(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    native, Process = _neon_native(store, register, tmp_path)
    for _ in range(2):
        frame_line = json.dumps({'jsonrpc': '2.0', 'method': 'session/update',
                                 'params': {'sessionId': None,
                                            'update': {'sessionUpdate': 'future_kind'}}}) + '\n'
        native.process = Process(frame_line.encode())
        native.on_channels = True
        native.catchup = {name: asyncio.Event() for name in ('stdout', 'stderr')}
        native.backlog = {'stdout': 0, 'stderr': 0}
        asyncio.run(native.stdout())
    [record] = register.health()['unknown']
    assert record['key'] == 'antigravity/session_update/future_kind'
    assert record['effect'] == 'recorded' and record['versions'] == ['1.5.26']
    assert native.record.get('durability') is None
    store.db.close()


# ---------------------------------------------------------------------------------------------- the V4 sites

def test_the_system_init_site_records_an_unknown_tool_once_and_never_raises_on_a_bad_list(tmp_path):
    async def run():
        host, serving, session, _clock = await setup(tmp_path)
        try:
            frame(session, {'type': 'system', 'subtype': 'init', 'tools': ['Bash', 'Grep', 'FUTURE_TOOL']})
            frame(session, {'type': 'system', 'subtype': 'init', 'tools': ['Bash', 'FUTURE_TOOL']})
            [record] = host.native_register.health()['unknown']
            assert record['key'] == 'claude/tool/FUTURE_TOOL' and record['count'] == 2
            attention = session.record.get('protocol_attention')
            frame(session, {'type': 'system', 'subtype': 'init', 'tools': 42})  # malformed: never a TypeError
            assert session.record.get('protocol_attention') == attention
            assert len(host.native_register.health()['unknown']) == 1
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def test_the_readback_site_records_an_unknown_effective_key_once(tmp_path):
    from claude_headless import controls

    async def run():
        host, serving, session, _clock = await setup(tmp_path)
        try:
            readback = {'effective': {'autoCompactEnabled': False, 'idleCompaction': False,
                                      'autoMemoryEnabled': False, 'fastMode': False, 'hooks': None,
                                      'env': {'DISABLE_CRON': '1', 'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1'},
                                      'futureKey': 1}}
            controls.resolve_readback(session, readback)
            controls.resolve_readback(session, readback)
            [record] = host.native_register.health()['unknown']
            assert record['key'] == 'claude/readback_key/futureKey' and record['count'] == 2
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def _transcript_payload(tmp_path, name, rows):
    from claude_headless.agy_context import Transcript
    from claude_headless.store import Store

    store = Store(tmp_path / f'state-{name}')
    run_dir = tmp_path / f'run-{name}'
    run_dir.mkdir()
    record = {'host_uuid': name, 'execution_id': name, 'generation': 1, 'native_session_id': 'native-' + name,
              'context_epoch': 0, 'run_dir': str(run_dir), 'labels': {}, 'role': 'worker'}
    root = tmp_path / ('native-' + name)
    root.mkdir()
    transcript = root / 'transcript_full.jsonl'
    transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    return store, record, Transcript(store, record), {'conversationId': 'native-' + name,
                                                       'transcriptPath': str(transcript),
                                                       'artifactDirectoryPath': str(root)}


def test_the_transcript_sites_record_an_unknown_type_and_status_only_on_the_live_transcript(tmp_path):
    rows = [{'step_index': 0, 'type': 'FUTURE_STEP', 'source': 'MODEL', 'status': 'DONE', 'content': 'one'}]

    # A read-only Transcript (the observer's shadow, a context report): no register, so no write at all.
    store, _record, read_only, payload = _transcript_payload(tmp_path / 'read', 'readonly', rows)
    assert read_only.native_register is None
    result = read_only.observe(payload)
    assert result['ok'] is True, result
    assert store.meta_get(META_KEY) is None

    # The live one: Native wires the host's register, and the same row is recorded once per name.
    store2, _record2, live, payload2 = _transcript_payload(tmp_path / 'live', 'live', rows)
    live.native_register = Register(store2)
    result2 = live.observe(payload2)
    assert result2['ok'] is True, result2
    records = {record['key']: record for record in live.native_register.health()['unknown']}
    assert list(records) == ['antigravity/step_type/FUTURE_STEP']
    assert records['antigravity/step_type/FUTURE_STEP']['effect'] == 'recorded'
    assert store2.meta_get(META_KEY)['records']

    # An unknown STATUS never reaches a normalized row: the reader already refuses that record as unavailable
    # ("unsupported completion status"), so the status branch of the site stays silent and nothing is written.
    store3, _record3, refused, payload3 = _transcript_payload(
        tmp_path / 'refused', 'refused',
        [{'step_index': 0, 'type': 'FUTURE_STEP', 'source': 'MODEL', 'status': 'FUTURE_STATUS', 'content': 'x'}])
    refused.native_register = Register(store3)
    result3 = refused.observe(payload3)
    assert result3['ok'] is False and 'unsupported completion status' in result3['reason']
    assert store3.meta_get(META_KEY) is None


def test_the_acp_method_site_records_an_unknown_method_and_drives_nothing(tmp_path):
    store = make_store(tmp_path)
    register = Register(store)
    native, _Process = _neon_native(store, register, tmp_path)
    before = {key: native.record.get(key) for key in ('protocol_unknown_reason', 'state')}
    native.project({'jsonrpc': '2.0', 'method': 'session/future', 'params': {'sessionId': None}}, cursor=1)
    native.project({'jsonrpc': '2.0', 'method': 'session/future', 'params': {'sessionId': None}}, cursor=2)
    [record] = register.health()['unknown']
    assert record['key'] == 'antigravity/acp_method/session/future' and record['count'] == 2
    assert {key: native.record.get(key) for key in before} == before  # drives nothing
    store.db.close()
