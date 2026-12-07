"""H2.1 of part 2 ([ap:DSXMTG] §3.5, §6): ``card_writer.claude_card``, the Claude writer of ``card/1``.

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
"""
import ast
import copy
import glob
import itertools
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
    assert card['episode'] == {'state': 'closed', 'input': MID, 'outcome': 'unknown'}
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
        assert sc.settled(card) is False and sc.phase(card) == 'done'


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
    assert facts(primary_turn_open=True)['episode'] == {'state': 'open', 'input': MID, 'outcome': None}
    assert facts(last_input_uuid=None)['episode'] == {'state': 'none', 'input': None, 'outcome': None}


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
    assert sc.may_close(card, mode='forced')['code'] == 'owner_uncertain'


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


def test_the_writer_imports_nothing_h1_is_changing():
    tree = ast.parse(Path(card_writer.__file__).read_text(encoding='utf-8'))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert modules == {'session_card', 'settlement'}
