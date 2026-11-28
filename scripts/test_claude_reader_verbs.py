"""The hand-off and the store-only Reader verbs (line B, contract rev 1 §6, slice 2): with the Reader on, each is
answered by the Reader byte for byte as the core answers it in-process on the same store (Reader off), error replies
included, and core verbs never leave the core.

One store populated by a real fixture session (events, raw frames, rows, receipts) plus a permission, an incident, a
recovery and a quota check; one scratch host on it, switched off, on and off again by the operator's switch.
"""
import json

from test_claude_reader_kit import call, exchange, health, populate, start_host, stop_host, until


def _packets(facts):
    eid, generation, sid = facts['execution_id'], facts['generation'], facts['sid']
    first_mid = facts['mids'][0]
    frames = facts['frames']
    foreign = '0' * 32 + ':1'
    return [
        ('receipt', {'execution_id': eid, 'message_uuid': first_mid}),
        ('receipt', {'execution_id': eid, 'message_uuid': '00000000-0000-4000-8000-000000000000'}),
        ('receipt', {'execution_id': eid}),                                   # KeyError: the core's envelope
        ('receipt', {'execution_id': 'cc-not-a-uuid', 'message_uuid': first_mid}),
        ('permission_receipt', {'execution_id': eid, 'generation': generation, 'request_id': 'perm-1'}),
        ('permission_receipt', {'execution_id': eid, 'generation': generation + 5, 'request_id': 'perm-1'}),
        ('permission_receipt', {'execution_id': eid, 'generation': generation, 'request_id': 'none'}),
        ('replay', {}),
        ('replay', {'limit': 3}),
        ('replay', {'execution_id': eid, 'limit': 500}),
        ('replay', {'execution_id': eid, 'cursor': frames[0], 'limit': 2}),
        ('replay', {'cursor': foreign}),
        ('replay', {'cursor': frames[0].rpartition(':')[0] + ':999999999'}),
        ('replay', {'limit': 'many'}),
        ('raw', {'cursor': frames[0]}),
        ('raw', {'cursor': frames[1], 'start': 3, 'length': 5}),
        ('raw', {'cursor': frames[0], 'start': -1}),
        ('raw', {'cursor': foreign}),
        ('raw_frames', {'cursors': frames[:6] + [foreign, 'nonsense', frames[0].rpartition(':')[0] + ':999999999']}),
        ('raw_frames', {'cursors': frames, 'budget': 64}),
        ('raw_frames', {'cursors': 'not-a-list'}),
        ('rows', {'execution_id': eid}),
        ('rows', {'execution_id': eid, 'from_seq': 0, 'limit': 2}),
        ('rows', {'execution_id': eid, 'scope': 'main', 'from_seq': -1}),
        ('rows', {'execution_id': eid, 'from_seq': 0, 'by_origin': 'x'}),
        ('rows', {'execution_id': eid, 'agent_window': [-1, None]}),
        ('rows_changed', {'execution_id': eid}),
        ('rows_changed', {'execution_id': eid, 'since_changed': 0, 'after_seq': 0, 'limit': 1}),
        ('rows_changed', {'execution_id': eid, 'unexpected': 1}),             # TypeError: the core's envelope
        ('row_witnesses', {'execution_id': eid}),
        ('row_diagnostics', {'execution_id': eid}),
        ('row_diagnostics', {'execution_id': eid, 'scope': 'main', 'offset': 1, 'limit': 1}),
        ('incidents', {}),
        ('incidents', {'execution_id': eid, 'limit': 1}),
        ('incidents', {'cursor': foreign}),
        ('incident', {'execution_id': eid, 'incident_id': 'inc-1'}),
        ('incident', {'execution_id': eid, 'incident_id': 'missing'}),
        ('recoveries', {}),
        ('recoveries', {'execution_id': eid}),
        ('quota_checks', {}),
        ('rows', 'params-not-an-object'),                                    # ValueError: params must be object
    ]


def _answers(sock, packets):
    return [exchange(sock, {'method': method, 'params': params}) for method, params in packets]


def _switch(sock, to):
    call(sock, 'reader_switch', to=to)
    if to == 'on':
        until(lambda: health(sock)['reader']['state'] == 'serving', timeout=10)
    else:
        until(lambda: health(sock)['reader']['state'] == 'off', timeout=10)


def test_store_verbs_are_byte_identical_with_the_reader_on_and_off(tmp_path):
    facts = populate(tmp_path)
    assert len(facts['frames']) >= 6
    sock = tmp_path / 'h.sock'
    start_host(facts['root'], sock, reader='off')
    try:
        packets = _packets(facts)
        before = _answers(sock, packets)
        _switch(sock, 'on')
        handed = health(sock)['reader']['handed_off']
        with_reader = _answers(sock, packets)
        link = health(sock)['reader']
        assert link['handed_off'] == handed + len(packets)       # every one of them went to the Reader
        _switch(sock, 'off')
        after = _answers(sock, packets)
        for (method, params), off1, on, off2 in zip(packets, before, with_reader, after):
            assert on in (off1, off2), (method, params, on[:300], off1[:300])
        kinds = {json.loads(reply)['ok'] for reply in with_reader}
        assert kinds == {True, False}                             # answers and refusals both compared
        errors = {json.loads(reply).get('error') for reply in with_reader}
        assert {'KeyError', 'ValueError', 'TypeError'} <= errors
    finally:
        stop_host(sock)


def test_core_verbs_never_leave_the_core(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    start_host(root, sock)
    try:
        handed = health(sock)['reader']['handed_off']
        for method, params in [('health', {}), ('watch_status', {}), ('account_status', {}),
                               ('observer_inventory', {}), ('observations', {}), ('observer_switch_inventory', {}),
                               ('tool_snapshot', {}), ('control_receipt', {}), ('context_status', {}),
                               ('get_context_usage', {}), ('observer_recoveries', {}), ('no-such-verb', {})]:
            exchange(sock, {'method': method, 'params': params})
        assert health(sock)['reader']['handed_off'] == handed
        # The Catalog serves at once on an empty store: list, program_activity and the six questions go to the Reader,
        # so the restart's readiness proof (health, then one list page) is the Reader's answer, never a refusal.
        assert health(sock)['questions'] == 1
        page = call(sock, 'list', all=True, summary=True, paged=True, limit=1)
        assert page['records'] == [] and call(sock, 'program_activity')['programs'] == []
        answers = {method: json.loads(exchange(sock, {'method': method, 'params': {}}))
                   for method in ('session', 'live', 'inventory', 'changes', 'quota', 'seat_facts')}
        assert {method for method, answer in answers.items() if answer['ok']} == {'live', 'quota'}
        assert {answer['error'] for answer in answers.values() if not answer['ok']} == {'QuestionRefused'}
        assert health(sock)['reader']['handed_off'] == handed + 2 + 6
    finally:
        stop_host(sock)
