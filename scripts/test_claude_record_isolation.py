"""Rev-4 unreadable-row isolation: no replacement session and no live record lost to inventory decoding."""
import json
import sqlite3
import uuid

import pytest

from claude_headless.host import witness
from claude_headless.store import Store
from test_claude_adoption import Scratch, emit, line


BAD = [b'{bad json', b'[]', b'null', b'"text"', b'12', b'false',
       b'{"broken":"\xff","result_identities":[]}', '{"valid":"utf16"}'.encode('utf-16')]


def cell(db, sid):
    return db.execute('SELECT CAST(record AS BLOB) FROM sessions WHERE sid=?', (sid,)).fetchone()[0]


@pytest.mark.parametrize('raw', BAD)
def test_session_inventories_leave_bad_cells_untouched_but_exact_lookup_raises(tmp_path, raw):
    store = Store(tmp_path / 'state')
    good, bad = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        store.put('sessions', good, {'native_uuid': good, 'generation': 1})
        # CAST simulates the invalid UTF-8 TEXT-cell case as well as ordinary damaged JSON.
        store.db.execute('INSERT INTO sessions VALUES (?,CAST(? AS TEXT))', (bad, raw))
        store.db.commit()
        store.session_cache = None
        assert [r['native_uuid'] for r in store.sessions()] == [good]
        assert [sid for sid, _, _ in store.cached_sessions()] == [good]
        assert bad in store.unreadable_sessions
        with pytest.raises((ValueError, TypeError)):
            store.get('sessions', bad)
        assert cell(store.db, bad) == raw
    finally:
        store.db.close()
    # Migrate/reopen also fetches cells as bytes, including when a migration keyword is present.
    reopened = Store(tmp_path / 'state')
    try:
        assert cell(reopened.db, bad) == raw
        assert [sid for sid, _, _ in reopened.cached_sessions()] == [good]
    finally:
        reopened.db.close()


@pytest.mark.parametrize('raw', BAD)
def test_undecodable_live_row_does_not_block_a_host_or_allow_an_overwriting_launch(tmp_path, raw):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        bad, good = scratch.launch(), scratch.launch()
        scratch.stop_host()
        db = sqlite3.connect(scratch.root / 'host.sqlite3')
        original = cell(db, bad['native_uuid'])
        db.execute('UPDATE sessions SET record=CAST(? AS TEXT) WHERE sid=?', (raw, bad['native_uuid']))
        db.commit()
        db.close()
        emit(bad, line({'type': 'assistant', 'uuid': 'unreadable-gap', 'message': {'role': 'assistant', 'content': []}}))
        for _ in range(2):
            client = scratch.start()
            health = client.call('health')
            assert health['warm']['uncertain'] == [bad['execution_id']]
            assert health['warm']['adopted'] == [good['execution_id']]
            assert bad['execution_id'] not in [r['execution_id'] for r in client.call('list')]
            mid = scratch.send(good, 'good remains served')
            scratch.wait(lambda: client.call('receipt', execution_id=good['execution_id'], message_uuid=mid).get('completed'))
            with pytest.raises(RuntimeError):
                client.call('state', execution_id=bad['execution_id'])
            with pytest.raises(RuntimeError):
                client.call('launch', native_uuid=bad['native_uuid'], cwd=str(tmp_path), model='haiku',
                            effort='low', system_prompt='must not overwrite', role='worker')
            assert witness(bad['pid']) == bad['process_witness']
            scratch.stop_host()
            db = sqlite3.connect(scratch.root / 'host.sqlite3')
            assert cell(db, bad['native_uuid']) == raw
            incidents = [json.loads(r[0]) for r in db.execute('SELECT body FROM incidents WHERE sid=?', (bad['native_uuid'],))]
            named = [r for r in incidents if r['incident_id'] == 'undecodable-session-record']
            assert len(named) == 1 and named[0]['escalation']['target'] == 'Dan'
            assert named[0]['generation'] is None
            db.close()
        db = sqlite3.connect(scratch.root / 'host.sqlite3')
        db.execute('UPDATE sessions SET record=CAST(? AS TEXT) WHERE sid=?', (original, bad['native_uuid']))
        db.commit()
        db.close()
        client = scratch.start()
        scratch.wait(lambda: scratch.ready(bad))
        restored = scratch.state(bad)
        assert (restored['pid'], restored['process_witness'], restored['generation']) == (
            bad['pid'], bad['process_witness'], bad['generation'])
        scratch.wait(lambda: any(e['detail'].get('uuid') == 'unreadable-gap' for e in client.call(
            'replay', execution_id=bad['execution_id'], limit=500)['events']))
        assert not client.call('recoveries', execution_id=bad['execution_id'])
