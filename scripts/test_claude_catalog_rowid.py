"""The existing Catalog hook follows the session UPSERT target, not another table's last insertion."""
from contextlib import nullcontext
import json
import uuid

import pytest

from claude_headless import catalog
from test_claude_headless_host import close, host_at


@pytest.mark.parametrize('batched', [False, True], ids=['direct', 'outer-batch'])
def test_card_rowid_survives_an_intervening_insertion_and_preserves_typed_columns(tmp_path, batched):
    host = host_at(tmp_path)
    try:
        store = host.store
        sid = str(uuid.uuid4())
        record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1,
                  'owner': 'host', 'state': 'ready', 'initialized': True,
                  'first_turn_at': 123.0, 'labels': {'title': 'Before the update'}}
        store.put('sessions', sid, record)
        original = store.db.execute('SELECT rowid FROM sessions WHERE sid=?', (sid,)).fetchone()[0]
        history = json.dumps([{'generation': 1, 'auth_witness': None}])
        store.db.execute('UPDATE sessions SET prior_generations_json=?,stdin_closed_generation=? WHERE sid=?',
                         (history, 1, sid))
        store.db.commit()

        with store.batch() if batched else nullcontext():
            for n in range(3):
                rid = f'fixture-control-{n}'
                store.put('controls', sid, {'request_id': rid, 'status': 'success', 'generation': 1}, rid)
            assert store.db.execute('SELECT last_insert_rowid()').fetchone()[0] != original
            store.put('sessions', sid, {**record, 'labels': {'title': 'After the update'}})

        answer = catalog.session(store.db, id=record['execution_id'], fields='card')['row']
        assert answer['record_rowid'] == answer['session_rowid'] == original
        assert answer['card1']['labels']['title'] == 'After the update'
        typed = store.db.execute(
            'SELECT first_turn_at,prior_generations_json,stdin_closed_generation FROM sessions WHERE sid=?',
            (sid,)).fetchone()
        assert tuple(typed) == (123.0, history, 1)
    finally:
        close(host)
