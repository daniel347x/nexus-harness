"""``since`` and ``wait`` (line B, contract rev 1 §7, rulings 31, 34, 48-50): on v1 ``rows_changed`` V is the rows' own
``changed`` stamp; found at once or within the wait, the answer is the ordinary one, byte for byte; at the deadline it
is ``{changed: false, version}``; a hold holds a connection only, and only while the Reader is on. (The ``session`` and
``changes`` holds read line A's cards and are proven once A merges.)
"""
import json
import sqlite3
import time

import pytest

from claude_headless.catalog import QuestionRefused, hold_terms
from test_claude_reader_kit import call, exchange, health, populate, start_host, stop_host, until


def test_hold_terms_split_and_refuse():
    assert hold_terms('replay', {'since': 3}) == ({'since': 3}, None, 0)
    assert hold_terms('changes', {'since': 4, 'role': 'worker'}) == ({'since': 4, 'role': 'worker'}, None, 0)
    assert hold_terms('changes', {'since': 4, 'wait': 5}) == ({'since': 4}, 4, 5)
    assert hold_terms('session', {'id': 'cc-x', 'since': 9}) == ({'id': 'cc-x'}, 9, 0)
    assert hold_terms('rows_changed', {'execution_id': 'cc-x', 'since': 7, 'wait': 2.5}) == (
        {'execution_id': 'cc-x', 'since_changed': 7}, 7, 2.5)
    assert hold_terms('rows_changed', {'execution_id': 'cc-x', 'since_changed': 7, 'wait': 1}) == (
        {'execution_id': 'cc-x', 'since_changed': 7}, 7, 1)
    for method, params in [('session', {'id': 'cc-x', 'wait': 5}), ('session', {'id': 'cc-x', 'since': -1}),
                           ('changes', {'since': 'x', 'wait': 1}), ('rows_changed', {'since': 1, 'wait': 61}),
                           ('rows_changed', {'since': 2, 'since_changed': 3}),
                           ('rows_changed', {'since': True})]:
        with pytest.raises(QuestionRefused):
            hold_terms(method, params)


def test_rows_changed_since_and_wait(tmp_path):
    facts = populate(tmp_path)
    sock, eid = tmp_path / 'h.sock', facts['execution_id']
    start_host(facts['root'], sock, reader='off')
    try:
        refused = json.loads(exchange(sock, {'method': 'rows_changed', 'params': {'execution_id': eid, 'since': 0}}))
        assert not refused['ok']                                  # the Reader off: a hold is refused, as before
        assert 'since_wait' not in health(sock)
        plain = exchange(sock, {'method': 'rows_changed', 'params': {'execution_id': eid}})
        call(sock, 'reader_switch', to='on')
        until(lambda: health(sock)['reader']['state'] == 'serving', timeout=10)
        assert health(sock)['since_wait'] == 1
        # Something past V already: exactly the ordinary answer, no added key.
        assert exchange(sock, {'method': 'rows_changed',
                               'params': {'execution_id': eid, 'since': 0, 'wait': 5}}) == plain
        assert json.loads(plain)['result']['rows']
        db = sqlite3.connect(facts['root'] / 'host.sqlite3')
        top, last_seq = db.execute("SELECT MAX(changed), MAX(seq) FROM rows WHERE sid=? AND scope='main'",
                                   (facts['sid'],)).fetchone()
        db.close()
        past = {'execution_id': eid, 'since': top, 'after_seq': last_seq}
        started = time.monotonic()
        unchanged = json.loads(exchange(sock, {'method': 'rows_changed', 'params': {**past, 'wait': 1}}))
        assert unchanged == {'ok': True, 'result': {'changed': False, 'version': top}}
        assert 0.9 <= time.monotonic() - started < 3.0
        assert json.loads(exchange(sock, {'method': 'rows_changed', 'params': past})) == unchanged  # wait 0: at once
        # A held caller holds a connection only, and wakes on a new row past V.
        import socket as socket_module
        from test_claude_reader_kit import framed, read_reply
        with socket_module.socket(socket_module.AF_UNIX) as held:
            held.connect(str(sock))
            held.settimeout(30)
            held.sendall(framed({'method': 'rows_changed', 'params': {**past, 'wait': 30}}))
            until(lambda: health(sock)['reader']['held'] == 1, timeout=10)
            db = sqlite3.connect(facts['root'] / 'host.sqlite3')
            db.execute('INSERT INTO rows SELECT sid, scope, seq + 100000, ordinal, origin, generation, kind, uuid, '
                       'changed + 1000, body_changed, body FROM rows WHERE sid=? AND scope=? LIMIT 1',
                       (facts['sid'], 'main'))
            db.commit()
            db.close()
            woke = time.monotonic()
            answer = json.loads(read_reply(held))
            assert answer['ok'] and len(answer['result']['rows']) == 1  # the one row past V (its body is a copy)
            assert time.monotonic() - woke < 1.0
        refusal = json.loads(exchange(sock, {'method': 'rows_changed',
                                             'params': {'execution_id': eid, 'since': 1, 'since_changed': 2}}))
        assert refusal == {'ok': False, 'error': 'QuestionRefused',
                           'message': 'since and since_changed name the same stamp: give one',
                           'code': 'question_refused'}
    finally:
        stop_host(sock)
