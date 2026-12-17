"""H2.1 of part 2 ([ap:DSXMTG] §3.5, §6): the host's Claude and Neon writers of ``card/1``.

§3.5's equivalence, asserted over every Claude record fixture and a generated corpus:

1. ``settled(claude_card(record))`` equals ``settlement_blockers(record, require_native=True) == []`` (the settled
   clock's predicate is the one ``NativeSession.update`` runs today, on a resident session);
2. ``may_close(…, mode='operator')['ok']`` equals ``NativeSession.close_blockers(record, 'manual') == []`` with
   ``close_input``'s ownership check added (``Host.session``: a resident session at that generation, owner ``host``).

**The record fixtures** are every literal record dict in ``scripts/test_*claude*.py`` and
``scripts/claude_headless/test_*.py`` (read with ``ast``, never run). Fixtures those files build in helpers are not
literal; **the generated corpus** stands for them, crossing every hold ``settlement._settlement_holds`` can return, and
every owner, state and native-state shape it reads, singly and in pairs.

**Named rows** (where card/1's operator close refuses and today's admits; never the other way):
- a due wake and protocol attention: today's operator close waives both (advisory holds), card/1 states them as
  ``work.wake`` and ``work.coverage`` because ``phase`` reads them. The Conductor's ruling on §3.5 (socket [ap:O6CGXH]);
- a generation launching without native state (``native_state_required`` false): §3.5 reads ``launching`` and
  ``initializing`` as ``starting``, which ``may_close`` rule 4 refuses;
- an open primary turn the native state already reports idle: §3.5 reads ``primary_turn_open`` as an open episode,
  which settlement does not read; card/1 is then neither settled nor closable (the one row in both equivalences).

The Neon half pins the record mapping, unfinished observer facts, no-turn and no-Stop cases, effective schedule
accounting, stored-card publication and the stale/pending adapter contract. U5 and §3.7's row table runs from actual
records through this writer in ``test_session_card.py``.
"""
import ast
import copy
import glob
import itertools
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import session_card as sc
from claude_headless import card_writer
from claude_headless.card_writer import claude_card
from claude_headless.host import NativeSession
from claude_headless.settlement import settlement_blockers

SCRIPTS = Path(__file__).resolve().parent
CC = 'cc-00000000-0000-4000-8000-0000000000c2'
MID = '00000000-0000-4000-8000-000000000003'
WITNESS = {'pid': 4242, 'start_ticks': '99', 'boot_id': 'fixture boot'}
SIGNAL = {'owner', 'state', 'native_session_state', 'native_state_required', 'pending_message_uuids',
          'background_tasks', 'background_level_known', 'primary_turn_open'}


@pytest.mark.parametrize('state,run_dir,detail', [
    ('launch_failed', None, {'state': 'launch_failed', 'has_run_dir': False}),
    ('launch_failed', '/tmp/g000002', {'state': 'launch_failed', 'has_run_dir': True}),
    ('launch_blocked', None, {'state': 'launch_blocked'}),
])
def test_w1_f1_launch_failure_run_directory_evidence(state, run_dir, detail):
    record = {'execution_id': CC, 'state': state, 'owner': 'gone', 'generation': 0, 'run_dir': run_dir}
    card = claude_card(record, live=(0, None, 0, None))
    assert next(f['detail'] for f in card['faults'] if f['code'] == state) == detail


def test_stored_pre_cutover_colon_item_is_normalized_not_refused():
    """A record stored before the structured-reason cutover (96 exited sessions on 12-17) carries its item's reason
    colon-packed; its card still writes, so the Catalog never retries one failing card forever (to-do [ap:CW3XTU])."""
    legacy = 'collection_refused:no_settings_readback'
    record = {'execution_id': CC, 'state': 'exited', 'owner': 'gone', 'generation': 1,
              'items': [{'key': [CC, 1, legacy], 'reason': legacy, 'raised_at': 1796610000.0, 'detail': None,
                         'disposed': None}]}
    card = claude_card(record, live=(0, None, 0, None))
    assert card['items'][0]['key'][2] == {'code': 'collection_refused', 'subtype': 'no_settings_readback'}
    with pytest.raises(ValueError):
        sc.item(CC, 1, legacy, raised_at=1796610000.0)  # new producers stay strict


def _harvest():
    """Every literal dict in the Claude test files that reads as a host record (``owner`` and another record key)."""
    files = sorted(glob.glob(str(SCRIPTS / 'test_*claude*.py')) + glob.glob(str(SCRIPTS / 'claude_headless' /
                                                                                  'test_*.py')))
    found = []
    for path in files:
        tree = ast.parse(Path(path).read_text(encoding='utf-8'), path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict) or not all(isinstance(k, ast.Constant) for k in node.keys if k):
                continue
            keys = {k.value for k in node.keys if k is not None}
            if 'owner' in keys and len(keys & SIGNAL) >= 2:
                try:
                    record = ast.literal_eval(node)
                except ValueError:
                    continue  # built from names: the generated corpus stands for it
                found.append((f'{os.path.basename(path)}:{node.lineno}', {'execution_id': CC, **record}))
    return found


BASE = {'execution_id': CC, 'generation': 2, 'owner': 'host', 'state': 'ready', 'native_session_state': 'idle',
        'native_state_required': True, 'background_level_known': True, 'background_tasks': {},
        'pending_message_uuids': [], 'last_input_uuid': MID, 'process_witness': WITNESS, 'settled_since': 50.0,
        'labels': {'kind': 'seat', 'quick': True}, 'role': 'worker'}
FACTS = [
    {'pending_message_uuids': ['m2']}, {'setting_control_pending': True}, {'settings_mismatch': True},
    {'native_retry_active': True}, {'background_unsettled': True}, {'background_tasks': {'t1': {'status': 'x'}}},
    {'native_wake_pending': True}, {'pending_recovery': 'r1'}, {'protocol_attention': True},
    {'pending_native_requests': {'q1': {}}}, {'native_queued_turns': 2}, {'financial_route_attention': True},
    {'stdout_eof': True}, {'pending_control_requests': ['c1']}, {'infrastructure_error': 'disk full'},
    {'owner': 'unknown'}, {'owner': 'draining'}, {'state': 'ownership_unknown'},
    {'native_session_state': 'running'}, {'native_session_state': 'requires_action'},
    {'native_session_state': 'unknown'}, {'native_session_state': None},
    {'native_state_required': False}, {'native_state_required': False, 'native_session_state': None},
    {'background_level_known': None}, {'background_level_known': False, 'background_level_cursor': 'c:1'},
    {'state': 'launching'}, {'state': 'initializing'}, {'state': 'launch_blocked'}, {'state': 'input_closing'},
    {'owner': 'gone', 'state': 'exited'}, {'owner': 'gone', 'state': 'launch_failed'}, {'owner': 'gone'},
    {'primary_turn_open': True}, {'last_input_uuid': None}, {'pending_escalations': ['e1']},
    {'archived': {'at': 1796610000000, 'key': 'k', 'by': 'history'}},
]


def _generated():
    rows = [('base', copy.deepcopy(BASE))]
    rows += [(f'single {n}', {**copy.deepcopy(BASE), **copy.deepcopy(fact)}) for n, fact in enumerate(FACTS)]
    rows += [(f'pair {a}+{b}', {**copy.deepcopy(BASE), **copy.deepcopy(FACTS[a]), **copy.deepcopy(FACTS[b])})
             for a, b in itertools.combinations(range(len(FACTS)), 2)]
    return rows


CORPUS = _harvest() + _generated()


def _resident(record):
    """Whether the host would hold a session for this record: a live owner, never a tombstone."""
    return record.get('owner') in ('host', 'draining') and not record.get('archived')


def _card(record, resident=None):
    resident = _resident(record) if resident is None else resident
    return claude_card(record, live=(int(resident), 1796610000.0 if resident else None, 0, None))


def _today_operator(record, resident):
    blockers = NativeSession.close_blockers(SimpleNamespace(settlement_probe=None), record, 'manual')
    return blockers == [] and record.get('owner') == 'host' and resident


def _named(record):
    """The shape that makes card/1's operator close refuse where today's admits, and the code it answers."""
    if record.get('primary_turn_open') is True:
        return 'open primary turn, native idle', 'own_turn'
    if record.get('owner') == 'host' and record.get('state') in ('launching', 'initializing'):
        return 'launching without native state', 'not_ready'
    if record.get('native_wake_pending'):
        return 'due wake', 'wake_due'
    if record.get('protocol_attention'):
        return 'protocol attention', 'work_unknown'
    return None, None


def test_the_record_fixtures_are_read():
    harvested = _harvest()
    assert len(harvested) >= 20
    assert {record['owner'] for _name, record in harvested} >= {'host', 'gone', 'unknown'}


@pytest.mark.parametrize('name,record', CORPUS, ids=[name for name, _record in CORPUS])
def test_settled_is_todays_settlement(name, record):
    before = copy.deepcopy(record)
    card = _card(record)
    assert record == before                                    # the writer never changes its record
    if not _resident(record):
        assert sc.settled(card) is False                       # only a resident session's clock runs, as today
        return
    today = settlement_blockers(record, require_native=True) == []
    if today and _named(record)[0] == 'open primary turn, native idle':
        assert sc.settled(card) is False
    else:
        assert sc.settled(card) is today


@pytest.mark.parametrize('name,record', CORPUS, ids=[name for name, _record in CORPUS])
def test_the_operator_close_is_todays(name, record):
    for resident in sorted({_resident(record), False}):
        card = _card(record, resident)
        answer = sc.may_close(card, mode='operator')
        today = _today_operator(record, resident)
        shape, code = _named(record)
        if today and shape:
            assert answer == {'ok': False, 'code': code, 'eligible_at': None}, shape
        else:
            assert answer['ok'] is today, answer
        if not today:
            assert answer['ok'] is False                       # never looser than today


@pytest.mark.parametrize('name,record', CORPUS, ids=[name for name, _record in CORPUS])
def test_claude_equivalence_through_the_catalog_stored_form(name, record):
    """H2.1-wire: the Catalog's actual stored card1 has the same predicate answers as its one writer."""
    from claude_headless.catalog.cards import derive
    live = (int(_resident(record)), 1796610000.0 if _resident(record) else None, 0, None)
    columns, body = derive(record, live)
    assert body['card1'] == claude_card(record, live=live)
    row = {**columns, 'version': 7, 'record_rowid': 9, 'session_rowid': 9, 'card': json.dumps(body)}
    adapted = sc.from_claude_row(row, store_identity='fixture catalog')
    assert sc.settled(adapted) == sc.settled(body['card1'])
    assert sc.may_close(adapted, mode='operator') == sc.may_close(body['card1'], mode='operator')


def test_the_named_shapes_are_exactly_these():
    hit = set()
    for _name, record in CORPUS:
        if _today_operator(record, _resident(record)):
            hit.add(_named(record)[0])
    assert hit - {None} == {'due wake', 'protocol attention', 'launching without native state',
                            'open primary turn, native idle'}


# ---------------------------------------------------------------------------------------------- the mapping (§3.5)

def test_a_settled_resident_seat():
    card = _card(copy.deepcopy(BASE))
    assert (card['format'], card['runtime'], card['id'], card['generation'], card['class']) == (
        'card/1', 'claude', CC, 2, 'job')
    assert card['process'] == {'state': 'alive', 'ready': True, 'witness': WITNESS, 'absence_proved': False,
                               'released': None, 'unreleased_generations': 0, 'transport': 'pipe'}
    assert card['episode'] == {'state': 'closed', 'input': MID, 'outcome': 'unknown', 'consumed': None}
    assert card['settled_since'] == {'mono': 50.0, 'boot_id': 'fixture boot', 'at': 1796610000.0}
    assert card['schedule'] == {'coverage': 'complete', 'calls': [], 'denied': 0}
    assert card['unknown'] == ['outcome'] and card['store'] == {'kind': 'host_claude', 'identity': None}
    assert (sc.phase(card), sc.settled(card), sc.may_send(card)['ok'], sc.socket_occupied(card)) == (
        'done', True, True, False)


@pytest.mark.parametrize('facts,advisories', [
    ({'setting_control_pending': True, 'pending_control_requests': ['c1']},
     ['setting_control_pending', 'pending_control_requests']),
    ({'background_level_known': None}, ['background_level_unknown']),                   # never tasked
    ({'state': 'launch_blocked', 'financial_route_attention': True},
     ['financial_route_attention', 'transport_not_ready']),
    ({'native_state_required': False, 'native_session_state': None}, ['native_not_idle']),
    ({'native_wake_pending': True, 'protocol_attention': True}, []),                     # stated, never advisory
])
def test_advisories_hold_the_collector_and_not_an_operator(facts, advisories):
    card = _card({**copy.deepcopy(BASE), **facts})
    assert card['work']['advisories'] == advisories
    if advisories:
        assert sc.may_close(card, mode='operator')['ok'] is True
        assert sc.may_close(card, mode='automatic', now_mono=10.0 ** 6, boot_id='fixture boot')['code'] == 'advisory'
        # P2 rev 2.4 B1 adds launch attention as a reading, without changing the advisory or close rule.
        assert sc.settled(card) is False
        assert sc.phase(card) == ('attention' if facts.get('state') == 'launch_blocked' else 'done')


def test_the_fixed_table():
    def facts(**values):
        return _card({**copy.deepcopy(BASE), **values})
    assert facts(pending_message_uuids=['a', 'b'], native_queued_turns=1)['work']['pending_inputs'] == 3
    assert facts(native_retry_active=True)['work']['retry'] is True
    tasks = facts(background_tasks={'t1': {}, 't2': {}})['work']
    assert (tasks['running'], [t['id'] for t in tasks['tasks']], tasks['coverage']) == (2, ['t1', 't2'], 'complete')
    assert facts(background_unsettled=True)['work']['coverage'] == 'unknown'
    assert facts(protocol_attention=True)['work']['coverage'] == 'unknown'
    assert facts(native_wake_pending=True)['work']['wake'] == 'pending'
    assert facts(pending_recovery='r1')['work']['recovery'] is True
    assert facts(native_session_state='requires_action')['turn']['state'] == 'in_progress'
    assert facts(native_session_state='unknown')['turn']['state'] == 'unknown'
    assert facts(owner='unknown')['process']['state'] == 'unknown'
    assert facts(state='ownership_unknown')['process']['state'] == 'unknown'
    assert facts(stdout_eof=True)['process']['state'] == 'draining'
    assert facts(state='input_closing')['process']['ready'] is False
    broken = facts(infrastructure_error='disk full')
    assert broken['process']['ready'] is False and broken['faults'] == [
        {'code': 'infrastructure_error', 'detail': 'disk full'}]
    assert facts(state='launching')['process']['state'] == 'starting'
    assert facts(primary_turn_open=True)['episode'] == {'state': 'open', 'input': MID, 'outcome': None, 'consumed': True}
    assert facts(primary_turn_open=True, pending_message_uuids=[MID])['episode'] == {
        'state': 'open', 'input': MID, 'outcome': None, 'consumed': False}
    assert facts(last_input_uuid=None)['episode'] == {'state': 'none', 'input': None, 'outcome': None, 'consumed': None}


def test_a_closed_process_keeps_only_what_outlives_it():
    gone = _card({**copy.deepcopy(BASE), 'owner': 'gone', 'state': 'exited', 'native_session_state': 'unknown',
                  'background_level_known': False, 'native_wake_pending': True, 'pending_recovery': 'r1',
                  'pending_message_uuids': ['m9']})
    assert gone['process']['state'] == 'absent' and gone['process']['absence_proved'] is True
    assert gone['turn']['state'] == 'idle' and gone['work']['wake'] == 'none' and gone['work']['coverage'] == 'complete'
    assert (gone['work']['pending_inputs'], gone['work']['recovery']) == (1, True)
    assert sc.phase(gone) == 'recovering' and sc.may_send(gone) == {'ok': True, 'code': None, 'resume': True}
    unproved = _card({**copy.deepcopy(BASE), 'owner': 'gone'})
    assert unproved['process']['absence_proved'] is False and sc.phase(unproved) == 'done'
    assert sc.socket_occupied(unproved) is True and sc.may_close(unproved, mode='forced')['code'] == 'gone'


def test_a_live_record_no_resident_session_owns_reads_unknown():
    card = _card(copy.deepcopy(BASE), resident=False)
    assert card['process']['state'] == 'unknown' and 'owner' in card['unknown']
    assert sc.may_close(card, mode='operator')['code'] == 'owner_uncertain'
    assert sc.may_close(card, mode='forced')['ok'] is True  # P2 rev 2.4 rule 3: the act still confirms the frontend witness.


def test_the_tombstone_class_and_identity():
    record = {**copy.deepcopy(BASE), 'role': 'Manager', 'labels': {'title': 'Conductor of everything'},
              'program': '[ap:FIXTUR]', 'socket': '[ap:SOCKET]', 'parent': 'cc-parent', 'agent': 'manager',
              'archived': {'at': 1796610000500, 'key': 'k', 'by': 'history'}}
    card = _card(record)
    assert card['class'] == 'manager'                          # rule C from typed facts, never the title
    assert card['identity'] == {'program': '[ap:FIXTUR]', 'socket': '[ap:SOCKET]', 'parent': 'cc-parent',
                                'role': 'Manager', 'agent': 'manager'}
    assert card['forgotten'] == {'at': 1796610000.5, 'decider': {'kind': 'unknown', 'ref': None, 'attested': False}}
    assert sc.phase(card) == 'gone'


def test_the_writer_uses_only_constructors_and_host_fact_helpers():
    tree = ast.parse(Path(card_writer.__file__).read_text(encoding='utf-8'))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert modules <= {'session_card', 'settlement', 'antigravity'}


# ---------------------------------------------------------------------------------------------- Neon (§3.5)

NEON_SOURCE = {'generation': 1, 'offset': 0, 'last_step': -1, 'prefix_ok': True, 'reconciled': True}


def neon_record(**facts):
    from test_agy_feed import execution
    return execution(**{
        'last_input_uuid': MID, 'turned_generation': 1, 'turn_started_by': 'input',
        'labels': {'kind': 'helper'}, 'process_witness': copy.deepcopy(WITNESS), 'channels': {},
        'settled_since': {'mono': 50.0, 'boot_id': 'fixture boot', 'at': 1796610000.0},
        'boundary_at': {'mono': 49.0, 'boot_id': 'fixture boot', 'at': 1796609999.0},
        'schedule_denied': [], 'schedule_scan': {'requests': {}, 'prefix_through': -1, 'live_from': 0},
        **facts})


def build_neon(record=None, *, source=None, report=None):
    from test_agy_feed import delivery
    # Resolve at call time so each new test fails at the base, not just module collection.
    return card_writer.neon_card(record if record is not None else neon_record(),
                                 source=copy.deepcopy(NEON_SOURCE) if source is None else source,
                                 delivery=delivery() if report is None else report)


def test_neon_record_mapping_and_rule_c():
    record = neon_record()
    built = build_neon(record)
    assert (built['format'], built['id'], built['runtime'], built['native_id'], built['generation'], built['class']) == (
        'card/1', record['execution_id'], 'neon', record['native_session_id'], 1, 'job')
    assert built['identity'] == {key: record.get(key) for key in ('program', 'socket', 'parent', 'role', 'agent')}
    assert built['labels'] == record['labels']
    assert built['process'] == {'state': 'alive', 'ready': True, 'witness': WITNESS, 'absence_proved': False,
                                'released': None, 'unreleased_generations': 0, 'transport': 'channels'}
    assert built['turn'] == {'state': 'idle', 'started_by': 'input', 'boundary_at': record['boundary_at']}
    assert built['episode'] == {'state': 'closed', 'input': MID, 'outcome': 'succeeded', 'consumed': None}
    assert built['settled_since'] == record['settled_since']
    assert built['work'] == {'coverage': 'complete', 'tasks': [], 'running': 0, 'wake': 'none',
                             'pending_inputs': 0, 'unconsumed_inputs': 0, 'retry': False, 'recovery': False,
                             'native_idle': True, 'advisories': []}
    assert built['schedule'] == {'coverage': 'complete', 'calls': [], 'denied': 0}
    assert built['store'] == {'kind': 'host_neon', 'identity': None}
    assert built['unknown'] == [] and 'writer' not in built
    assert sc.settled(built) and sc.may_close(built, mode='operator')['ok']
    for labels, role, expected in (({}, 'Manager', 'manager'), ({'kind': 'conductor'}, 'worker', 'conductor'),
                                   ({'standing_role': 'watch'}, 'worker', 'standing'),
                                   ({'kind': 'warm'}, 'worker', 'base'), ({'quick': True}, 'worker', 'job'),
                                   ({'title': 'Manager Conductor helper'}, 'worker', 'unknown'),
                                   ({'lifetime_class': 'standing', 'kind': 'helper'}, 'worker', 'standing')):
        assert build_neon({**record, 'labels': labels, 'role': role})['class'] == expected


@pytest.mark.parametrize('facts,state,ready', [
    ({'owner': 'unknown'}, 'unknown', True),
    ({'owner': 'gone'}, 'absent', True),
    ({'state': 'registered', 'setup_complete': False}, 'starting', False),
    ({'state': 'starting'}, 'starting', False),
    ({'state': 'initializing'}, 'starting', False),
    ({'state': 'initializing', 'start_failure': {'code': 'failed'}}, 'alive', False),
    ({'state': 'starting', 'protocol_unknown_reason': 'abandoned setup'}, 'alive', False),
    ({'state': 'initializing', 'terminal_error': {'category': 'runtime', 'message': 'failed'}}, 'alive', False),
    ({'choices': {'verified': False}}, 'alive', False),
])
def test_neon_process_facts(facts, state, ready):
    built = build_neon({**neon_record(), **facts})
    assert (built['process']['state'], built['process']['ready']) == (state, ready)


@pytest.mark.parametrize('change', [
    {}, {'process_witness': None}, {'generation': 2}, {'run_dir': '/another generation'},
    {'process_checked': False}, {'process_absent': False}, {'lock_held': True}, {'lock_held': None},
])
def test_neon_absence_is_the_whole_stored_proof(change):
    record = neon_record()
    record.update(owner='gone', run_dir='/fixture/generation-1')
    proof = {'process_witness': record['process_witness'], 'generation': 1, 'run_dir': record['run_dir'],
             'process_checked': True, 'process_absent': True, 'lock_held': False}
    record['owner_evidence'] = {**proof, **change}
    built = build_neon(record)
    assert built['process']['absence_proved'] is (not change)
    assert sc.socket_occupied(built) is bool(change)


@pytest.mark.parametrize('source,facts,report,transient', [
    ({'pending': {'reason': 'more to observe'}}, {}, {}, True),
    ({'prefix_ok': False}, {}, {}, False),
    ({'pending': {'reason': 'more to observe'}, 'prefix_ok': False}, {}, {}, False),
    ({'reconciled': False}, {}, {}, True),
    ({}, {'observation_unavailable': {'reason': 'native transcript is absent'}}, {}, False),
    ({'pending': {'reason': 'more to observe'}}, {'observation_unavailable': {'reason': 'absent'}}, {}, False),
    ({}, {}, {'observation_pending': True}, True),
])
def test_neon_unfinished_idle_observation_is_unknown(source, facts, report, transient):
    from test_agy_feed import delivery
    built = build_neon({**neon_record(), **facts}, source={**NEON_SOURCE, **source}, report=delivery(**report))
    assert built['work']['coverage'] == 'unknown' and 'observation' in built['unknown']
    assert ('observation_pending' in built['unknown']) is transient
    assert sc.phase(built) == 'unknown' and sc.may_close(built, mode='operator')['code'] == 'work_unknown'
    gone = build_neon({**neon_record(), 'owner': 'gone', **facts}, source={**NEON_SOURCE, **source},
                      report=delivery(**report))
    assert sc.phase(gone) == ('unknown' if transient else 'attention')
    if source.get('reconciled') is False:
        gate = card_writer.neon_card({**neon_record(), **facts}, source={**NEON_SOURCE, **source})
        assert gate['work']['coverage'] == 'unknown' and 'observation' in gate['unknown']
        assert 'observation_pending' in gate['unknown']


def test_neon_never_turned_and_an_end_without_stop():
    record = neon_record()
    # Truly never-turned generation carries no final_response and no current-generation input (P2 rev 2.6 §3.5).
    fresh = {**record, 'last_input_uuid': None, 'final_response': None, 'fully_idle': None}
    for turned in (None, 0):
        built = build_neon({**fresh, 'turned_generation': turned})
        assert built['work']['native_idle'] is True and built['work']['coverage'] == 'complete'
        assert built['episode'] == {'state': 'none', 'input': None, 'outcome': None, 'consumed': None}
    # Resumed unused generation inherits prior last_input_uuid from generation_history[-1].
    resumed = {**fresh, 'generation': 2, 'turned_generation': 1, 'last_input_uuid': MID,
               'generation_history': [{'generation': 1, 'last_input_uuid': MID}]}
    built_resumed = build_neon(resumed)
    assert built_resumed['work']['native_idle'] is True and built_resumed['work']['coverage'] == 'complete'
    assert built_resumed['episode'] == {'state': 'closed', 'input': MID, 'outcome': 'unknown', 'consumed': None}
    # Stamped turned_generation (from Native.prompt / PreInvocation) is never overridden to idle.
    for native_idle in (None, False):
        built = build_neon({**record, 'fully_idle': native_idle})
        assert built['work']['native_idle'] is native_idle
        assert built['work']['coverage'] == 'unknown' and 'native_idle' in built['unknown']
        assert sc.phase(built) == ('waiting' if native_idle is False else 'unknown')
    # Pre-H2.2 / missed-PreInvocation records without turned_generation are never overridden when turn evidence exists.
    for evidence in (
        {'fully_idle': False},
        {'final_response': {'stopReason': 'end_turn'}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PostInvocation': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PreToolUse': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PostToolUse': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'Stop': 1}}},
        {'last_input_uuid': MID},
        {'active_response': 'rpc-1'},
        {'pending_inputs': ['pending-1']},
    ):
        built = build_neon({**fresh, 'turned_generation': None, **evidence})
        expected_idle = evidence.get('fully_idle')
        assert built['work']['native_idle'] is expected_idle, evidence
        assert built['work']['coverage'] == 'unknown' and 'native_idle' in built['unknown'], evidence
    # Only a running task item (or pending wake) keeps coverage complete when native_idle is not True.
    ended_only = {'tasks': {'coverage': 'complete', 'items': [
        {'id': 'old', 'generation': 0, 'state': 'ended', 'end_reason': 'died_with_generation'}]}}
    assert build_neon({**record, 'fully_idle': False, **ended_only})['work']['coverage'] == 'unknown'
    for facts in ({'tasks': {'coverage': 'complete', 'items': [{'id': 't1', 'generation': 1}]}},
                  {'wake_pending': True}):
        assert build_neon({**record, 'fully_idle': False, **facts})['work']['coverage'] == 'complete'


@pytest.mark.parametrize('binding_processes,proved', [(0, True), (1, False)])
def test_p2_h23_census_proves_an_unwitnessed_setup_absent(binding_processes, proved):
    record = neon_record()
    record['run_dir'] = '/fixture/generation-1'
    record.update(owner='gone', process_witness=None, close={'state': 'closed', 'finished_by': 'no_process'},
        owner_evidence={'generation': record['generation'], 'run_dir': record['run_dir'],
            'census_checked': True, 'binding_processes': binding_processes})
    assert build_neon(record)['process']['absence_proved'] is proved


def test_neon_rev26_turn_episode_choices_and_delivery_faults():
    from test_agy_feed import delivery
    record = neon_record()
    # active_response opens episode, never turn.state (row 10 / RECON class 5).
    unanswered = build_neon({**record, 'own_turn': 'idle', 'active_response': 'rpc-9'})
    assert unanswered['turn']['state'] == 'idle' and unanswered['episode']['state'] == 'open'
    assert sc.phase(unanswered) == 'waiting' and sc.collection_bound(unanswered, 'own_turn') == sc.QUIET
    bg_wait = build_neon({**record, 'own_turn': 'idle', 'active_response': 'rpc-9', 'fully_idle': False,
                          'tasks': {'coverage': 'complete', 'items': [{'id': 't1', 'generation': 1}]}})
    assert sc.phase(bg_wait) == 'waiting' and sc.collection_bound(bg_wait, 'own_turn') == sc.STALL_BUSY
    # Closed current-generation episode requires positive end_turn final_response (row 1).
    for bad_final in (None, {'stopReason': 'max_tokens'}, 'end_turn'):
        no_reply = build_neon({**record, 'final_response': bad_final})
        assert no_reply['episode'] == {'state': 'closed', 'input': MID, 'outcome': 'failed', 'consumed': None}
        assert sc.phase(no_reply) == 'attention'
    legacy = build_neon({**record, 'last_input_uuid': None, 'final_response': {'stopReason': 'end_turn'}})
    assert legacy['episode'] == {'state': 'closed', 'input': None, 'outcome': 'succeeded', 'consumed': None}
    # Post-setup choices_unverified fault (rows 5 & 14); no fault before setup_complete.
    unv = build_neon({**record, 'setup_complete': True, 'choices': {'verified': False, 'reason': 'model drifted'}})
    assert {'code': 'choices_unverified', 'detail': 'model drifted'} in unv['faults']
    assert sc.phase(unv) == 'attention'
    pre_setup = build_neon({**record, 'setup_complete': False, 'choices': {'verified': False}})
    assert not any(f['code'] == 'choices_unverified' for f in pre_setup['faults'])
    # Delivery (b) faults: required_incomplete & complete=False on idle/absent without observation_pending (rows 7 & 9).
    retained = {'result_id': 'r1', 'required': True, 'input_uuid': MID, 'state': 'retained'}
    req_inc = build_neon(report=delivery(complete=False, required_incomplete=True,
                                         incomplete_result_ids=['r1'], results=[retained]))
    assert req_inc['faults'] == [{'code': 'delivery_incomplete', 'detail': {'count': 1}}]
    assert sc.phase(req_inc) == 'attention'
    # Running live turn does not trip (b) faults yet.
    running_inc = build_neon({**record, 'own_turn': 'running', 'fully_idle': False},
                             report=delivery(complete=False, required_incomplete=True, results=[retained]))
    assert running_inc['faults'] == []
    # Never-turned fresh generation with complete=False and non-incomplete hook coverage gets no delivery fault.
    fresh = {**record, 'turned_generation': None, 'last_input_uuid': None, 'final_response': None, 'fully_idle': None,
             'hook_coverage': {'state': 'unknown', 'counts': {}}}
    assert build_neon(fresh, report=delivery(complete=False))['faults'] == []
    assert any(f['code'] == 'delivery_incomplete' for f in build_neon(
        {**fresh, 'hook_coverage': {'state': 'incomplete', 'counts': {}}},
        report=delivery(complete=False))['faults'])


def test_neon_permanent_observation_dominates_transient_pending_and_faults():
    """P2 rev 2.6 §3.5: permanent observation_unavailable / prefix_ok=False / continuity_lost dominates transient
    reconciled=False / delivery.observation_pending so absent sessions read attention and clause (b) faults stay."""
    from test_agy_feed import delivery

    retained = {'result_id': 'r-perm', 'required': True, 'input_uuid': MID, 'state': 'retained'}
    stale_delivery = delivery(complete=False, required_incomplete=True, observation_pending=True,
                              incomplete_result_ids=['r-perm'], results=[retained])

    for label, rec_over, src_over in (
        ('obs_unavailable_current_gen',
         {'observation_unavailable': {'generation': 1, 'reason': 'corrupt'}},
         {'reconciled': False, 'pending': True}),
        ('obs_unavailable_legacy_truthy',
         {'observation_unavailable': 'legacy gone'},
         {'reconciled': False}),
        ('prefix_ok_false',
         {},
         {'prefix_ok': False, 'reconciled': False, 'pending': True}),
        ('continuity_lost',
         {},
         {'continuity_lost': True, 'reconciled': False}),
    ):
        built = build_neon({**neon_record(), 'owner': 'gone', **rec_over},
                           source={**NEON_SOURCE, **src_over}, report=stale_delivery)
        assert 'observation' in built['unknown'], label
        assert 'observation_pending' not in built['unknown'], (label, built['unknown'])
        assert sc.phase(built) == 'attention', (label, sc.phase(built))
        assert any(f['code'] == 'delivery_incomplete' for f in built['faults']), (label, built['faults'])

    # Prior-generation observation_unavailable does NOT dominate generation 2's transient reconciled=False.
    gen2 = build_neon(
        {**neon_record(), 'generation': 2, 'owner': 'gone',
         'observation_unavailable': {'generation': 1, 'reason': 'prior gen gone'}},
        source={**NEON_SOURCE, 'generation': 2, 'reconciled': False},
        report=stale_delivery,
    )
    assert 'observation_pending' in gen2['unknown']
    assert sc.phase(gen2) == 'unknown'
    assert not any(f['code'] == 'delivery_incomplete' for f in gen2['faults'])


def test_neon_work_counts_all_tasks_and_deduplicates_pending_inputs():
    record = neon_record()
    tasks = [{'id': f'task {n}', 'generation': 1, 'state': 'running', 'end_reason': None} for n in range(23)]
    tasks.append({'id': 'old task', 'generation': 0, 'state': 'ended', 'end_reason': 'died_with_generation'})
    record.update(tasks={'coverage': 'complete', 'items': tasks}, fully_idle=False,
                  pending_inputs=['input a', 'input b'], pending_message_uuids=['input b', 'input c'],
                  native_retry_active=True)
    work = build_neon(record)['work']
    assert (len(work['tasks']), work['tasks_count'], work['running'], work['pending_inputs'], work['retry']) == (
        20, 24, 23, 3, True)
    assert work['tasks'][0] == tasks[0]


@pytest.mark.parametrize('host_state,expected,coverage', [
    ('completed', 'ended', 'complete'),
    ('finished', 'ended', 'complete'),
    ('done', 'ended', 'complete'),
    ('canceled', 'ended', 'complete'),
    ('cancelled', 'ended', 'complete'),
    ('killed', 'ended', 'complete'),
    ('failed', 'ended', 'complete'),
    ('error', 'ended', 'complete'),
    (' FINISHED ', 'ended', 'complete'),
    ('running', 'running', 'complete'),
    (' RUNNING ', 'running', 'complete'),
    ('pending', 'running', 'complete'),
    ('paused', 'running', 'complete'),
    ('awaiting input', 'running', 'complete'),
    ('unknown', 'running', 'unknown'),
    ('unfamiliar native status', 'running', 'unknown'),
    ('ended', 'ended', 'complete'),
])
def test_neon_normalizes_host_task_states(host_state, expected, coverage):
    task = {'id': 'native task', 'generation': 1, 'state': host_state,
            'end_reason': 'died_with_generation' if host_state == 'ended' else None}
    record = neon_record(tasks={'coverage': coverage, 'items': [task]})
    before = copy.deepcopy(record)
    work = build_neon(record)['work']
    assert work['tasks'] == [{**task, 'state': expected}]
    assert work['running'] == (1 if expected == 'running' else 0)
    assert work['coverage'] == coverage
    assert record == before


def test_neon_faults_are_typed_and_delivery_is_current_turn_only():
    record = neon_record()
    record.update(terminal_error={'category': 'interrupted', 'message': 'The native turn was cancelled'},
                  native_model_mismatch={'reason': 'A different model answered'},
                  protocol_unknown_reason='An input has no exact receipt')
    built = build_neon(record)
    assert built['episode']['outcome'] == 'interrupted'
    assert {fault['code'] for fault in built['faults']} == {'terminal_error', 'model_mismatch', 'uncertain_input'}
    assert sc.phase(built) == 'attention' and sc.settled(built)
    for category in ('provider', 'protocol', 'runtime', 'unknown'):
        assert build_neon({**record, 'terminal_error': {'category': category, 'message': 'A failure'}})[
            'episode']['outcome'] == 'failed'
    from test_agy_feed import delivery
    result = {'result_id': 'r1', 'required': True, 'state': 'incomplete', 'reason': 'Delivery is incomplete'}
    for facts, fault in (({'input_uuid': MID}, True), ({'input_uuid': 'old input'}, False),
                         ({'input_uuid': 'old input', 'inherited_unresolved': True}, True),
                         ({'required': False}, False)):
        built = build_neon(report=delivery(results=[{**result, **facts}]))
        assert any(row['code'] == 'delivery_incomplete' for row in built['faults']) is fault
    gate = card_writer.neon_card(neon_record(), source=NEON_SOURCE)
    assert gate['faults'] == [] and 'delivery' in gate['unknown']


def test_neon_effective_schedule_counts_are_recomputed_by_generation():
    record = neon_record()
    record.update(
        native_schedules=[{'tool_call_id': 'ran', 'generation': 1, 'source': 'hook', 'CronExpression': '* * * * *'},
                          {'tool_call_id': 'timer', 'generation': 0, 'source': 'hook', 'DurationSeconds': 30}],
        schedule_scan={'requests': {'1': 0, '2': 0, '3': 1}, 'prefix_through': 3, 'live_from': 4},
        schedule_denied=[{'tool_call_id': 'denied', 'generation': 0, 'hook_cursor': 'h1'}])
    built = build_neon(record)
    assert built['schedule'] == {'coverage': 'complete', 'denied': 1, 'calls': [
        {'key': 'hook:ran', 'generation': 1, 'kind': 'cron', 'source': 'hook'},
        {'key': 'hook:timer', 'generation': 0, 'kind': 'timer', 'source': 'hook'},
        {'key': 'transcript:0:0', 'generation': 0, 'kind': 'unknown', 'source': 'transcript'},
        {'key': 'transcript:1:0', 'generation': 1, 'kind': 'unknown', 'source': 'transcript'}]}
    assert sc.may_close(built, mode='operator')['code'] == 'schedule'
    record['schedule_denied'].extend([{'tool_call_id': 'later', 'generation': 0},
                                      {'tool_call_id': 'latest', 'generation': 1}])
    assert [call['source'] for call in build_neon(record)['schedule']['calls']] == ['hook', 'hook']


def test_neon_delivery_fault_summarizes_the_bad_list_without_copying_proofs():
    from test_agy_feed import delivery
    rows = [{'result_id': f'r{n}', 'required': True, 'input_uuid': MID, 'state': state,
             'reason': 'A retained result is not delivered. ' * 100, 'proof': {'bytes': 'x' * 5000}}
            for n, state in enumerate(['incomplete', 'unknown', 'compacted'] * 100)]
    before = copy.deepcopy(rows)
    built = build_neon(report=delivery(results=rows))
    assert built['faults'] == [{'code': 'delivery_incomplete', 'detail': {'count': 300}}]
    assert rows == before and sc.phase(built) == 'attention' and sc.settled(built)


@pytest.mark.parametrize('scan,source,complete', [
    (None, {}, False),
    ({'requests': {}, 'prefix_through': 4, 'live_from': 6}, {}, False),
    ({'requests': {}, 'prefix_through': 5, 'live_from': 6}, {}, True),
    ({'requests': {}, 'prefix_through': 4, 'live_from': None}, {'last_step': 5}, False),
    ({'requests': {}, 'prefix_through': 5, 'live_from': None}, {'last_step': 5}, True),
    ({'requests': {}, 'prefix_through': -1, 'live_from': None}, {'offset': 0, 'last_step': -1}, True),
    ({'requests': {}, 'prefix_through': 5, 'live_from': 6, 'lost': []}, {}, True),
    ({'requests': {}, 'prefix_through': 5, 'live_from': 6, 'lost': [1]}, {}, False),
])
def test_neon_schedule_coverage(scan, source, complete):
    record = neon_record()
    record['schedule_scan'] = scan
    built = build_neon(record, source={**NEON_SOURCE, **source})
    assert built['schedule']['coverage'] == ('complete' if complete else 'unknown')
    record.pop('schedule_denied')
    assert build_neon(record)['schedule']['coverage'] == 'unknown'


def test_neon_passes_stored_levels_without_reading_or_mutating(monkeypatch):
    import builtins
    import time
    from claude_headless import antigravity
    record = neon_record()
    record.update(holds=[sc.hold('stays', 'item:1', admitted_at=1.0, admitted_by=sc.decider('watch_seat'))],
                  items=[sc.item(record['execution_id'], 1, 'work_unknown', raised_at=2.0)],
                  close={'state': 'closed', 'generation': 1, 'decider': sc.decider('manager', CC)},
                  owner='gone', release={'generation': 1, 'outstanding': [], 'released_at': 3.0})
    source = copy.deepcopy(NEON_SOURCE)
    from test_agy_feed import delivery
    report = delivery()
    before = copy.deepcopy((record, source, report))

    def forbidden(*args, **kwargs):
        raise AssertionError('A card writer must read no file, clock or process')
    with monkeypatch.context() as guard:
        for target, name in ((builtins, 'open'), (Path, 'read_bytes'), (os, 'stat'), (time, 'time'),
                             (time, 'monotonic'), (antigravity, 'owner_evidence')):
            guard.setattr(target, name, forbidden)
        built = build_neon(record, source=source, report=report)
    assert (record, source, report) == before
    assert (built['holds'], built['items']) == (record['holds'], record['items'])
    assert built['close']['state'] == 'closed' and built['process']['released'] is True
    assert built['process']['unreleased_generations'] == 0
    built['holds'][0]['ref'] = 'Only the detached card changes'
    assert (record, source, report) == before


def test_neon_card_body_is_additive_and_round_trips(tmp_path, monkeypatch):
    import json
    from claude_headless import agy_context, agy_reads
    from claude_headless.antigravity import Runtime
    from claude_headless.store import Store
    record = neon_record()
    record['run_dir'] = str(tmp_path / 'generation-1')
    monkeypatch.setattr(agy_context, 'context_report', lambda *args: {'ok': False, 'reason': 'Fixture only'})
    store = Store(tmp_path / 'host')
    try:
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], NEON_SOURCE, 1)
        body = agy_reads.card_body(store, record)
        assert body['card1'] == build_neon(record)
        version = agy_reads.version_of(store.db, record['host_uuid'])[0]
        assert Runtime.store_card(SimpleNamespace(store=store), record['host_uuid'], version, body)
        card_version, stored = agy_reads.stored_card(store.db, record['host_uuid'])
        assert stored == json.loads(json.dumps(body))
        current = sc.from_neon_body(stored, version=card_version, card_version=card_version, card_pending=False,
                                    store_identity='fixture store')
        assert sc.phase(current) == 'done' and current['writer']['behind'] is False
        assert sc.may_close(current, mode='operator')['ok'] is True
        for pending in (False, True):
            behind = sc.from_neon_body(stored, version=card_version + 1, card_version=card_version,
                                       card_pending=pending, store_identity='fixture store')
            assert behind['writer']['behind'] is True and sc.phase(behind) == 'unknown'
            assert sc.may_close(behind, mode='operator')['code'] == 'card_behind'
        state = agy_reads.stored_state(store.db, record['execution_id'])
        assert state['phase'] == 'done'
        # The reader functions are unchanged by this leg. They accept rows already carrying card1 without calling
        # the new writer, and give the exact same legacy answer if a reverted publisher omits the additive key.
        with monkeypatch.context() as guard:
            def forbidden(*args, **kwargs):
                raise AssertionError('A stored read must not build a card')
            guard.setattr(card_writer, 'neon_card', forbidden)
            guard.setattr(agy_reads, 'card_body', forbidden)
            assert agy_reads.stored_state(store.db, record['execution_id']) == state
            legacy_body = {key: value for key, value in stored.items() if key != 'card1'}
            store.db.execute('UPDATE agy_cards SET body=? WHERE host_uuid=?',
                             (json.dumps(legacy_body), record['host_uuid']))
            store.db.commit()
            assert agy_reads.stored_state(store.db, record['execution_id']) == state
    finally:
        store.db.close()
