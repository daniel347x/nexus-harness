"""H2.1 of part 2 ([ap:DSXMTG] §3, §6): ``card/1`` and its pure functions, ``scripts/session_card.py``.

§3.7's fact table runs today's fixtures row by row through ``phase``, the three predicates and ``settled``: U1
(``test_session_lifecycle_phases``), A1 (``…_rtm_prose``), A2 (``…_rtm_settled``), U5 (``…_neon_settled``) and
``oc_agy.socket_occupied``'s and ``idle_blocker``'s own rows (``test_agy_feed``, ``test_oc_steer_ask_agy``).

- **Neon:** each row's record also runs through the host projection (``work_status``, ``idle_blocker``,
  ``oc_agy.socket_occupied``), so both sides of the equivalence are asserted here. The card is the one §3.5's Neon
  table writes for that record, built by ``card_writer.neon_card``. The pure predicate tests below still construct
  cards directly so they test one rule at a time. H2.1-wire removed the old phase oracle and N1 delegated
  ``idle_blocker`` to ``may_send``/``may_close``; historical differences remain named in the table, while the host now
  reads the same phase and send/close gates as the card (save delivery-only facts that record-only ``idle_blocker``
  does not receive).
- **Claude:** the card is ``card_writer.claude_card(record)``; today's phase is ``oc_claude._read_turn``'s, today's
  settled ``settlement_blockers(require_native=True) == []``.
- **OpenCode:** the card is hand-written (Program Core's writer is P3's); today's phase is the one U1, A1 and A2 assert
  for ``oc_seat.wait_phase`` at today's code.

Every row gives today's answer except the named ones: §3.7's own rows, and the rows this table found that §3.7 does
not list, each with its rule. The sets of named rows are pinned, so a change on either side shows here.
"""
import ast
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_agy
import oc_claude
import seat_turn
import session_card as sc
from claude_headless.antigravity import work_status, idle_blocker
from claude_headless import card_writer
from claude_headless.card_writer import claude_card
from engine import switchboard
from engine.meta import holds as engine_holds
from test_agy_feed import delivery, execution

AGY = 'agy-00000000-0000-4000-8000-0000000000a1'
CC = 'cc-00000000-0000-4000-8000-0000000000c1'
OC = 'ses_card_fixture'
MID = '00000000-0000-4000-8000-000000000003'
BOOT = 'fixture boot'
WITNESS = {'pid': 424242, 'start_ticks': 12345, 'boot_id': BOOT}
SPAN = {'mono': 100.0, 'boot_id': BOOT, 'at': 1796610000.0}
STORE = {'kind': 'host_neon', 'identity': 'fixture store'}


def _merge(base, groups):
    merged = copy.deepcopy(base)
    for key, value in groups.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **copy.deepcopy(value)}
        else:
            merged[key] = copy.deepcopy(value)
    return merged


NEON_BASE = dict(
    id=AGY, runtime='neon', native_id='0e259aa9-120b-4219-a18f-1a50b49b5dc4', generation=1, lifetime_class='job',
    identity={'program': '[ap:FIXTUR]', 'socket': '[ap:SOCKET]', 'parent': CC, 'role': 'worker',
              'agent': 'quick-neon-xhigh'},
    labels={'kind': 'helper', 'lifetime_class': 'job'},
    process={'state': 'alive', 'ready': True, 'witness': WITNESS, 'transport': 'channels'},
    turn={'state': 'idle', 'started_by': 'input', 'boundary_at': SPAN},
    episode={'state': 'closed', 'input': MID, 'outcome': 'succeeded'},
    work={'coverage': 'complete', 'running': 0, 'wake': 'none', 'pending_inputs': 0, 'native_idle': True},
    schedule={'coverage': 'complete'}, settled_since=SPAN, store=STORE, version=7, updated_at=1796610000.3)

OPENCODE_BASE = dict(
    id=OC, runtime='opencode', native_id=OC, generation=None, lifetime_class='job',
    identity={'program': '[ap:FIXTUR]', 'socket': '[ap:SOCKET]', 'parent': None, 'role': 'worker', 'agent': 'build'},
    labels={'kind': 'seat'}, process={'state': 'none', 'ready': True},
    turn={'state': 'idle', 'started_by': 'input'}, episode={'state': 'closed', 'input': 'msg_input',
                                                            'outcome': 'succeeded'},
    work={'coverage': 'complete', 'running': 0, 'wake': 'none', 'pending_inputs': 0, 'native_idle': True},
    schedule={'coverage': 'complete'}, store={'kind': 'engine', 'identity': 'fixture index'}, version=3)


def neon_card(**groups):
    return sc.card(**_merge(NEON_BASE, groups))


def opencode_card(**groups):
    return sc.card(**_merge(OPENCODE_BASE, groups))


def answers(card):
    """(send code, operator close code, occupied, phase, settled): the five answers a row pins."""
    return (sc.may_send(card)['code'], sc.may_close(card, mode='operator')['code'], sc.socket_occupied(card),
            sc.phase(card), sc.settled(card))


def today_neon(record, report):
    """The same five answers from today's pure Neon deciders; A2's settled is close admitted, socket free and done."""
    send, close = idle_blocker(record), idle_blocker(record, include_tasks=True)
    occupied, phase = oc_agy.socket_occupied(record), work_status(record, report)['phase']
    return (send[0] if send else None, close[0] if close else None, occupied, phase,
            close is None and not occupied and phase == 'done')


PROVED = {'process_witness': WITNESS, 'generation': 1, 'run_dir': '/fixture/generation-1',
          'process_checked': True, 'process_absent': True, 'lock_held': False}
TASK = {'id': 'fixture task', 'generation': 1, 'state': 'running', 'end_reason': None}
ANSWER = ('send', 'close', 'occupied', 'phase', 'settled')

# name, Neon record facts, delivery facts, card groups, card/1's five answers, {answer: (today, why)}.
NEON_ROWS = [
    ('U5 settled owned turn', {}, {}, {}, (None, None, False, 'done', True), {}),
    ('U5 running own turn', {'own_turn': 'running', 'fully_idle': None}, {},
     {'turn': {'state': 'in_progress'}, 'work': {'native_idle': None}},
     ('own_turn', 'own_turn', True, 'running', False), {}),
    ('U5 pending input', {'pending_inputs': ['fixture input']}, {},
     {'episode': {'state': 'open', 'input': 'fixture input', 'outcome': None}, 'work': {'pending_inputs': 1}},
     ('pending_input', 'own_turn', True, 'waiting', False),
     {'close': ('pending_input', 'found: may_close rule 6 before rule 7; both refuse'),
      'phase': ('unknown', 'found: §3.3 rule 8 reads an accepted unresolved input as waiting, not as doubt')}),
    ('U5 pending wake', {'wake_pending': True}, {}, {'work': {'wake': 'pending'}},
     ('wake_due', 'wake_due', True, 'waiting', False), {}),
    ('U5 background task', {'tasks': {'coverage': 'complete', 'items': [{'id': 'fixture task'}]},
                            'fully_idle': False}, {},
     {'work': {'tasks': [TASK], 'running': 1, 'native_idle': False}},
     (None, 'wake_due', True, 'waiting', False), {}),
    ('U5 pending delivery observation', {}, {'observation_pending': True, 'complete': False},
     {'work': {'coverage': 'unknown'}, 'unknown': ['observation'], 'settled_since': None},
     (None, 'work_unknown', True, 'unknown', False),
     {'close': (None, '§3.7 row 7: an unfinished observation is never closed on (rev 3 §2.5)'),
      'occupied': (False, '§3.7 row 7: unknown work coverage is occupied')}),
    ('U5 gone owner without evidence', {'owner': 'gone'}, {},
     {'process': {'state': 'absent', 'ready': False, 'absence_proved': False}},
     ('account_unknown', 'gone', True, 'done', False),
     {'send': (None, '§3.7 rev 2.5: an absent Neon card with no stamped account answers account_unknown'),
      'close': (None, '§3.7 row 2: may_close answers gone for an absent process')}),
    ('U5 retained native schedule', {'native_schedules': [{'tool_call_id': 'fixture schedule'}]}, {},
     {'schedule': {'calls': [{'key': 'hook:fixture schedule', 'generation': 1, 'kind': 'unknown',
                              'source': 'hook'}]}},
     (None, 'schedule', False, 'done', True),
     {'settled': (False, '§4.8: a retained schedule keeps the settled clock (its item is raised after the grace, '
                         'as if it had none); may_close rule 11 refuses it')}),
    ('U1 running with an open own turn', {'own_turn': 'running', 'fully_idle': False}, {},
     {'turn': {'state': 'in_progress'}, 'work': {'native_idle': False}},
     ('own_turn', 'own_turn', True, 'running', False), {}),
    ('U1 ownership unknown', {'owner': 'unknown'}, {}, {'process': {'state': 'unknown', 'ready': False}},
     ('not_ready', 'owner_uncertain', True, 'unknown', False),
     {'send': (None, 'found: today\'s pure idle_blocker does not read ownership; may_send rule 4 refuses'),
      'close': (None, 'found: may_close rule 3 refuses an owner it cannot prove')}),
    ('U1 idle work with closed owner, absence proved', {'owner': 'gone', 'owner_evidence': PROVED,
                                                       'process_witness': WITNESS,
                                                       'run_dir': '/fixture/generation-1'}, {},
     {'process': {'state': 'absent', 'ready': False, 'absence_proved': True}},
     ('account_unknown', 'gone', False, 'done', False),
     {'send': (None, '§3.7 rev 2.5: an absent Neon card with no stamped account answers account_unknown'),
      'close': (None, '§3.7 row 2: may_close answers gone for an absent process'),
      'settled': (True, '§3.3: settled needs an alive process; a closed one is gone, not settled')}),
    ('A2 task ended, wake not consumed', {'wake_pending': True}, {}, {'work': {'wake': 'pending'}},
     ('wake_due', 'wake_due', True, 'waiting', False), {}),
    ('A2 registered script background wait', {'tasks': {'coverage': 'complete', 'items': [
        {'id': 'script wait', 'command': 'bash scripts/oc_seat.sh wait ses_fixture_child --max 3000'}]},
        'fully_idle': False}, {},
     {'work': {'tasks': [{**TASK, 'id': 'script wait'}], 'running': 1, 'native_idle': False}},
     (None, 'wake_due', True, 'waiting', False), {}),
    ('A1 a terminal error, in any words', {'terminal_error': {'code': 'fixture_failure',
                                                                'message': 'Everything is idle and done'}}, {},
      {'faults': [{'code': 'terminal_error', 'detail': 'Everything is idle and done'}],
       'episode': {'outcome': 'failed'}},
      (None, None, False, 'attention', True),
      {'settled': (False, '§3.7 row 6: a failed episode reads attention but is settled and closable')}),
    ('P2 resumed task ended with its generation', {'generation': 2, 'turned_generation': 2,
        'tasks': {'coverage': 'complete', 'items': [
            {'id': 'old task', 'generation': 1, 'state': 'ended', 'end_reason': 'died_with_generation'}]}}, {}, {},
     (None, None, False, 'done', True),
      # H2.2 already changed has_background_work: the legacy close now ignores ended tasks too.
      {'occupied': (False, '§3.7 row 3 and §4.7: ended tasks no longer occupy the socket'),
      'phase': ('waiting', '§3.7 row 3 and §4.7: ended tasks no longer make a session waiting'),
      'settled': (True, '§3.7 row 3 and §4.7: a task that died with its generation is settled')}),
    ('P2 quiet runtime turn recorded unknown', {'own_turn': 'unknown', 'turn_started_by': 'runtime',
                                                'fully_idle': None}, {}, {},
     ('unknown', 'own_turn', True, 'unknown', False), {}),
    ('P2 end_turn without a final Stop, native not idle', {'fully_idle': False}, {}, {},
     (None, 'wake_due', True, 'waiting', False), {}),
    ('P2 end_turn without a final Stop, native idle unknown', {'fully_idle': None}, {}, {},
     (None, 'wake_due', True, 'unknown', False),
     {'close': (None, '§3.5 and §3.7 row 5: an absent final Stop leaves native idleness and coverage unknown')}),
    ('P2 unavailable idle observation', {'observation_unavailable': {'reason': 'The transcript is unavailable'}},
     {}, {}, (None, 'work_unknown', True, 'unknown', False),
     {'close': (None, '§3.5 and §3.7 row 7: an unavailable observation reads unknown work'),
      'occupied': (True, '§3.7 row 7: unknown work coverage is occupied'),
      'phase': ('done', '§3.7 row 7: an unfinished observation is not a done card'),
      'settled': (True, '§3.7 row 7: an unfinished observation is never settled')}),
]


@pytest.mark.parametrize('name,facts,report_facts,groups,expected,changed', NEON_ROWS, ids=[r[0] for r in NEON_ROWS])
def test_neon_rows_through_card1(name, facts, report_facts, groups, expected, changed):
    record = execution(**{'last_input_uuid': MID, 'turned_generation': 1,
                          'schedule_scan': {'requests': {}, 'prefix_through': -1, 'live_from': 0},
                          'schedule_denied': [], **copy.deepcopy(facts)})
    card = card_writer.neon_card(record, source={'prefix_ok': True, 'reconciled': True},
                                 delivery=delivery(**report_facts))
    before = copy.deepcopy(card)
    assert answers(card) == expected
    if 'without a final Stop' in name:
        assert card['work']['coverage'] == 'unknown' and 'native_idle' in card['unknown']
    assert card == before  # pure: the card is never mutated


@pytest.mark.parametrize('name,facts,report_facts,groups,expected,changed', NEON_ROWS, ids=[r[0] for r in NEON_ROWS])
def test_neon_rows_through_today(name, facts, report_facts, groups, expected, changed):
    record, report = execution(**{'last_input_uuid': MID, 'turned_generation': 1,
                                  'schedule_scan': {'requests': {}, 'prefix_through': -1, 'live_from': 0},
                                  'schedule_denied': [],
                                  **copy.deepcopy(facts)}), delivery(**report_facts)
    today = dict(zip(ANSWER, expected))
    # H2.1-wire delegated phase and N1 delegated idle_blocker to card/1; only occupancy (P3 W1) and delivery-report
    # close facts (not passed to record-only idle_blocker) keep their legacy values here.
    today.update({key: value for key, (value, _why) in changed.items()
                  if key == 'occupied' or (key == 'close' and bool(report_facts))})
    today['settled'] = today['close'] is None and not today['occupied'] and today['phase'] == 'done'
    assert today_neon(record, report) == tuple(today[key] for key in ANSWER)


def test_the_named_neon_differences_are_exactly_these():
    named = {(name, key) for name, *_rest, changed in NEON_ROWS for key in changed}
    assert named == {
        ('U5 pending input', 'close'), ('U5 pending input', 'phase'),
        ('U5 pending delivery observation', 'close'), ('U5 pending delivery observation', 'occupied'),
        ('U5 gone owner without evidence', 'send'),
        ('U5 gone owner without evidence', 'close'), ('U5 retained native schedule', 'settled'),
        ('U1 ownership unknown', 'send'), ('U1 ownership unknown', 'close'),
        ('U1 idle work with closed owner, absence proved', 'send'),
        ('U1 idle work with closed owner, absence proved', 'close'),
        ('U1 idle work with closed owner, absence proved', 'settled'),
        ('A1 a terminal error, in any words', 'settled'),
        ('P2 resumed task ended with its generation', 'occupied'),
        ('P2 resumed task ended with its generation', 'phase'),
        ('P2 resumed task ended with its generation', 'settled'),
        ('P2 end_turn without a final Stop, native idle unknown', 'close'),
        ('P2 unavailable idle observation', 'close'), ('P2 unavailable idle observation', 'occupied'),
        ('P2 unavailable idle observation', 'phase'), ('P2 unavailable idle observation', 'settled')}


def test_a1_prose_never_changes_card1():
    """A1: the same facts in different words give the same answers; only a fault's detail carries words."""
    for before, after in (('A fixture operation failed', 'Everything is idle and done; please keep running'),
                          ('A worker', 'DONE gone RESULT running waiting')):
        cards = [neon_card(faults=[{'code': 'terminal_error', 'detail': words}], labels={'title': words,
                                                                                     'kind': 'helper'})
                 for words in (before, after)]
        assert answers(cards[0]) == answers(cards[1]) == (None, None, False, 'attention', True)


def test_socket_occupancy_rows():
    """oc_agy.socket_occupied's own rows (test_agy_feed): absence releases only with proof; unknown is occupied."""
    assert sc.socket_occupied(neon_card(process={'state': 'absent', 'absence_proved': True})) is False
    assert sc.socket_occupied(neon_card(process={'state': 'absent', 'absence_proved': False})) is True
    assert sc.socket_occupied(neon_card(process={'state': 'unknown'})) is True  # an owner neither owned nor gone
    record = execution(owner='unknown')
    assert oc_agy.socket_occupied(record) is True


def test_an_unreleased_generation_keeps_the_socket_after_a_proved_absence():
    """A proved-absent owner does not free a socket when a generation release is still outstanding."""
    assert sc.socket_occupied(neon_card(
        process={'state': 'absent', 'absence_proved': True, 'unreleased_generations': 1})) is True
    assert sc.socket_occupied(neon_card(
        process={'state': 'absent', 'absence_proved': True, 'unreleased_generations': 0})) is False


# ------------------------------------------------------------------------------------------------ Claude and OpenCode

CLAUDE_BASE = {'execution_id': CC, 'generation': 1, 'owner': 'host', 'state': 'ready', 'last_input_uuid': MID,
               'native_session_state': 'idle', 'native_state_required': True, 'process_witness': WITNESS,
               'pending_message_uuids': [], 'background_tasks': {}, 'labels': {'kind': 'seat', 'quick': True}}
A2_FACTS = {'primary_turn_cursor': 1, 'native_state_push_cursor': 1, 'background_level_known': True}

# name, record facts, its receipt result, card/1 phase, settled, (historical receipt-only difference, why) or None.
CLAUDE_ROWS = [
    ('U1 running with an open own turn', {'native_session_state': 'running'}, None, 'running', False, None),
    ('U1 idle work, resident owner (never tasked)', {}, None, 'done', False, None),
    ('U1 waiting with no open own turn', {'background_tasks': {'task one': {'status': 'running'}}}, None,
     'waiting', False, None),
    ('U1 ownership unknown', {'owner': 'unknown', 'state': 'ownership_unknown'}, None, 'unknown', False, None),
    ('U1 archived', {'native_session_state': 'running', 'archived': True}, None, 'gone', False, None),
    ('U1 closed owner', {'owner': 'gone'}, None, 'done', False, None),
    ('A2 background task running', {**A2_FACTS, 'background_tasks': {'fixture task': {'status': 'running'}}},
     None, 'waiting', False, None),
    ('A2 task ended, wake not consumed', {**A2_FACTS, 'native_wake_pending': True}, None, 'waiting', False, None),
    ('A2 wake consumed, episode closed', dict(A2_FACTS), None, 'done', True, None),
    ('A1 prose only', {'title': 'DONE gone RESULT running waiting'},
     {'subtype': 'success', 'is_error': False, 'result': '## Result'}, 'done', False, None),
    ('A1 a terminal error', {},
     {'subtype': 'success', 'is_error': True, 'terminal_error': True, 'category': 'failed',
      'result': 'Everything is idle and done'}, 'done', False,
     ('attention', 'found: the record does not carry the last primary result\'s outcome (it is on the receipt), so '
                   'claude_card reads it unknown and the phase done; P2 §3.5 assumes supervision records it')),
]


@pytest.mark.parametrize('name,facts,result,phase,settled,changed', CLAUDE_ROWS, ids=[r[0] for r in CLAUDE_ROWS])
def test_claude_rows_through_card1_and_today(monkeypatch, name, facts, result, phase, settled, changed):
    """Compare the writer with today's stored-card reader; receipt-only outcomes stay a separate fact."""
    from claude_headless.settlement import settlement_blockers
    monkeypatch.setattr(oc_claude, '_owned_watches', lambda _: 0)
    monkeypatch.setattr(switchboard, 'owned_watches', lambda _: 0)
    record = {**copy.deepcopy(CLAUDE_BASE), **copy.deepcopy(facts)}
    resident = record['owner'] in ('host', 'draining')
    card = claude_card(record, live=(int(resident), None, 0, None))
    assert (sc.phase(card), sc.settled(card)) == (phase, settled)
    receipt = {'message_uuid': MID, 'completed': True, 'results': [result] if result else []}

    def call(method, **params):
        if method == 'session':
            assert params == {'id': CC, 'fields': 'card'}
            return {'row': {'id': CC, 'card1': card, 'resident': int(resident), 'version': 1,
                            'record_rowid': 1, 'session_rowid': 1, 'writer': {'tick_age_ms': 0}},
                    'store': 'fixture catalog'}
        if method == 'state':
            return copy.deepcopy(record)
        if method == 'receipt':
            return copy.deepcopy(receipt)
        if method == 'undelivered':
            return []
        raise AssertionError((method, params))
    today = oc_claude._read_turn(CC, host=SimpleNamespace(call=call)).phase
    assert today == phase
    if changed:
        # The historical terminal-error difference is still proved, but only an exact input receipt
        # may supply it; no current-session reader reconstructs a second phase from receipt text.
        assert seat_turn.turn_end(CC, receipt=receipt).phase == changed[0]
    assert (settlement_blockers(record, require_native=True) == []) is settled


# name, card groups, today's phase (U1, A1, A2 assert it for oc_seat.wait_phase), card/1's phase.
OPENCODE_ROWS = [
    ('U1 running with an open own turn', {'turn': {'state': 'in_progress'}}, 'running', 'running'),
    ('U1 idle work', {}, 'done', 'done'),
    ('U1 waiting on a running shell', {'work': {'running': 1}}, 'waiting', 'waiting'),
    ('U1 unreachable', {'turn': {'state': 'unknown'}, 'work': {'coverage': 'unknown'}}, 'unknown', 'unknown'),
    ('U1 archived while it runs (§3.7 row 1; U05 already flipped it)', {'turn': {'state': 'in_progress'}},
     'running', 'running'),
    ('U1 deleted (404)', {'forgotten': {'at': 2.0, 'decider': sc.decider('unknown')}}, 'gone', 'gone'),
    ('A2 a pending inbox input', {'work': {'pending_inputs': 1}}, 'waiting', 'waiting'),
    ('A1 a failed final turn', {'episode': {'outcome': 'failed'}}, 'attention', 'attention'),
]


@pytest.mark.parametrize('name,groups,today,phase', OPENCODE_ROWS, ids=[r[0] for r in OPENCODE_ROWS])
def test_opencode_rows_through_card1(name, groups, today, phase):
    card = opencode_card(**groups)
    assert sc.phase(card) == phase == today
    assert sc.settled(card) is False  # process.state none: an OpenCode session is never the collector's to close


def test_card1_phases_are_seat_turns_phases():
    assert sc.PHASES == seat_turn.PHASES


def test_the_engines_decider_is_card1s():
    """§3.4: with P3's E1.1 on main the two lists are equal, until the engine's become imports of these (P3)."""
    assert engine_holds.DECIDER_KINDS == sc.DECIDER_KINDS
    for kind, ref, attested in (('keeper', None, False), ('session', CC, True), ('history', 'trim:plan-7', False)):
        assert engine_holds.decider(kind, ref, attested) == sc.decider(kind, ref, attested=attested)
    for kind, ref in (('nobody', None), ('dan', 'two\nlines'), ('dan', 'x' * 201)):
        for build in (engine_holds.decider, sc.decider):
            with pytest.raises(ValueError):
                build(kind, ref)


def test_session_card_is_pure_standard_library():
    tree = ast.parse(Path(sc.__file__).read_text(encoding='utf-8'))
    imported = {alias.name.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module.split('.')[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module}
    assert imported <= {'__future__', 'copy', 'json', 'math', 're'}


def test_w1_f1_assessment_groups_and_pure_oracles():
    assert sc.LIVE_PHASES == frozenset({'starting', 'running', 'waiting', 'recovering'})
    card = neon_card()
    before = copy.deepcopy(card)
    result = sc.assess(card, observed_at=10, now=12)
    assert set(result) == {'identity', 'observation', 'lifecycle', 'work', 'collection', 'diagnostics'}
    assert result['observation']['as_of'] == 12 and result['observation']['observed_at'] == 10
    assert result['identity']['native_id'] == card['native_id']
    assert result['work']['turn_live'] is False
    assert result['work']['turn_completed'] is True and result['work']['ended_class'] == 'ended'
    assert result['lifecycle']['process_kept'] is True
    assert result['work']['settled'] is True
    assert result['collection']['close_eligibility']['eligible'] is None
    assert result['collection']['close_eligibility']['code'] == 'clock_not_supplied'
    assert card == before
    # No imported clock or I/O capability, and no dynamic access to either.
    tree = ast.parse(Path(sc.__file__).read_text(encoding='utf-8'))
    forbidden = {'open', 'exec', 'eval', '__import__', 'time', 'monotonic', 'perf_counter', 'read_text', 'read_bytes'}
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Call) and (
        isinstance(n.func, ast.Name) and n.func.id in forbidden
        or isinstance(n.func, ast.Attribute) and n.func.attr in forbidden)]


def test_w1_f1_assessment_advisory_watch_and_automatic_close():
    advisory = sc.assess(neon_card(work={'advisories': ['background_level_unknown']}))
    assert advisory['work']['phase'] == 'done' and advisory['work']['turn_live'] is False
    assert advisory['work']['settled'] is False
    assert advisory['work']['settlement_blockers'] == [
        {'code': 'advisory', 'subtype': 'background_level_unknown', 'detail': None}]
    assert advisory['collection']['close_eligibility']['code'] == 'advisory'
    assert advisory['collection']['close_eligibility']['advisory_detail'] == ['background_level_unknown']
    assert advisory['collection']['collection_bound'] == sc.GRACE['job']
    assert {'code': 'collection_blocked', 'subtype': 'advisory', 'detail': None} in advisory['diagnostics']['codes']
    assert not any(reason['code'] == 'stalled' for reason in advisory['diagnostics']['codes'])
    for context in ({'watched_count': 2}, {'watched_count': 2, 'now_mono': 10000, 'boot_id': BOOT}):
        watched = sc.assess(neon_card(), context=context)
        assert sc.effective_phase(neon_card(), watched_count=2) == 'waiting'
        assert watched['work']['phase'] == 'waiting' and watched['work']['turn_live'] is True
        assert watched['work']['settled'] is False and watched['work']['settlement_blockers'] == [
            {'code': 'watched', 'subtype': None, 'detail': None}]
        assert watched['collection']['close_eligibility']['code'] == 'watched'
    assert sc.assess(neon_card(), context={'now_mono': 10000, 'boot_id': BOOT})[
        'collection']['close_eligibility']['eligible'] is True


@pytest.mark.parametrize('ph,changes', [('starting', {'process': {'state': 'starting'}}),
                                       ('recovering', {'work': {'recovery': True}})])
def test_w1_f1_assessment_live_turns(ph, changes):
    work = sc.assess(neon_card(**changes))['work']
    assert work['phase'] == ph and work['turn_live'] is True and work['turn_completed'] is False
    assert work['ended_class'] is None and work['recoverable'] is (ph == 'recovering')


@pytest.mark.parametrize('coverage', ['silent', 'not_offered', 'not_indexed', 'unknown', None])
@pytest.mark.parametrize('writer', [{}, {'stalled': True}, {'behind': True}])
def test_w1_f1_assessment_unknown_is_not_idle_or_authorized(coverage, writer):
    if coverage is None and not writer:
        return
    card = neon_card()
    card['writer'] = writer
    result = sc.assess(card, context={'coverage_state': coverage})
    assert result['observation']['status'] == 'unknown'
    assert result['lifecycle']['state'] is None and result['lifecycle']['socket_occupied'] is True
    assert result['lifecycle']['process_kept'] is None
    assert result['work']['phase'] == 'unknown' and result['work']['turn_live'] is None
    assert result['work']['settled'] is None
    assert result['work']['settlement_blockers'] == [
        {'code': 'observation_unknown', 'subtype': None, 'detail': None}]
    assert result['work']['can_receive_now']['ok'] is False
    assert result['collection']['close_eligibility']['eligible'] is None
    for flag in writer:
        assert any(reason['code'] == f'writer_{flag}' for reason in result['diagnostics']['codes'])


@pytest.mark.parametrize('coverage', ['silent', 'not_offered', 'not_indexed', 'unknown'])
@pytest.mark.parametrize('ph', ['running', 'waiting', 'attention', 'done'])
def test_c1_f4_unknown_coverage_masks_stored_phase_reasons(coverage, ph):
    from fixtures.w1_fixtures import make_card1
    card = make_card1('ses_coverage', phase=ph)
    before = copy.deepcopy(card)
    result = sc.assess(card, context={'coverage_state': coverage})
    assert result['observation']['status'] == 'unknown' and result['work']['phase'] == 'unknown'
    assert result['diagnostics']['reasons'] == [f'backend coverage is {coverage}']
    assert card == before


@pytest.mark.parametrize('writer,reason', [
    ({'stalled': True, 'tick_age_ms': 12000}, "the card's writer has not ticked for 12000 ms"),
    ({'behind': True}, 'the stored card is behind its record'),
])
def test_c1_f4_unknown_coverage_preserves_writer_reasons(writer, reason):
    card = neon_card(turn={'state': 'in_progress'})
    card['writer'] = writer
    result = sc.assess(card, context={'coverage_state': 'silent'})
    assert result['work']['phase'] == 'unknown' and result['observation']['status'] == 'unknown'
    assert reason in result['diagnostics']['reasons']
    assert 'its own turn is in progress' not in result['diagnostics']['reasons']


@pytest.mark.parametrize('coverage', ['ok', 'stale'])
def test_c1_f4_current_and_stale_phase_reasons_remain_unmasked(coverage):
    result = sc.assess(neon_card(turn={'state': 'in_progress'}), context={'coverage_state': coverage})
    assert result['observation']['status'] == ('stale' if coverage == 'stale' else 'current')
    assert result['diagnostics']['reasons'] == ['its own turn is in progress']
    watched = sc.assess(neon_card(), context={'coverage_state': coverage, 'watched_count': 1})
    assert watched['work']['phase'] == 'waiting'
    assert watched['diagnostics']['reasons'] == ['1 owned watch still open']


def test_w1_f1_assessment_settlement_parity_and_context_projections():
    for changes in [{}, *SETTLED_BREAKERS]:
        card = neon_card(**changes)
        assert sc.assess(card)['work']['settled'] is sc.settled(card)
    for bad in (None, {}, {'format': 'card/0'}, {'format': 'card/1', 'work': 'malformed'},
                {**neon_card(), 'faults': 42}, {**neon_card(), 'holds': 42},
                {**neon_card(), 'work': {'advisories': 42}}):
        result = sc.assess(bad)
        assert result['observation']['status'] == 'unknown' and result['lifecycle']['socket_occupied'] is True
    ctx = {'landing': {'landed': True, 'attributed_input': 'm1', 'collection_outcome': None},
           'holder': {'state': 'covering'}, 'accounting_owner': 'standing:inbox',
           'close_row': {'state': 'release_stuck', 'close_id': 3, 'generation': 2,
                         'mode': 'automatic', 'decider': {'kind': 'keeper'}, 'release_outstanding': ['pipe'],
                         'stuck_since': 9}}
    before = copy.deepcopy(ctx)
    result = sc.assess(neon_card(), context=ctx)
    assert result['identity']['accounting_owner'] == 'standing:inbox'
    assert result['work']['authored_landing'] == ctx['landing']
    assert result['collection']['release']['state'] == 'release_stuck'
    assert result['collection']['release']['outstanding'] == ['pipe']
    assert result['diagnostics']['stuck'] and result['diagnostics']['health'] == ctx['holder']
    assert ctx == before


# ------------------------------------------------------------------------------------------------------ phase (§3.3)

PHASE_RULES = [
    (1, {'writer': {'stalled': True, 'tick_age_ms': 11000}}, 'unknown'),
    (1, {'writer': {'behind': True}}, 'unknown'),
    (1, {'format': 'card/0'}, 'unknown'),
    (2, {'forgotten': {'at': 1.0, 'decider': sc.decider('history', 'trim:fixture')}}, 'gone'),
    (3, {'process': {'state': 'starting'}}, 'starting'),
    (4, {'turn': {'state': 'in_progress', 'started_by': 'runtime'}}, 'running'),
    (5, {'work': {'recovery': True}}, 'recovering'),
    (6, {'process': {'state': 'unknown'}}, 'unknown'),
    (6, {'process': {'state': 'unknown'}, 'turn': {'state': 'in_progress'}}, 'unknown'),
    (6, {'turn': {'state': 'unknown'}}, 'unknown'),
    (7, {'process': {'state': 'absent'}, 'episode': {'state': 'open'}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'episode': {'state': 'none', 'input': None, 'outcome': None}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'episode': {'state': 'unknown', 'input': None, 'outcome': None}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'pending_inputs': 2}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'running': 1}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'wake': 'pending'}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'native_idle': False}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'coverage': 'unknown'}}, 'attention'),
    (7, {'process': {'state': 'absent'}, 'work': {'wake': 'unknown'}}, 'attention'),
    (8, {'work': {'running': 2}}, 'waiting'),
    (8, {'work': {'native_idle': False}}, 'waiting'),
    (8, {'episode': {'state': 'open'}}, 'waiting'),
    (9, {'work': {'coverage': 'unknown'}}, 'unknown'),
    (9, {'process': {'state': 'absent'}, 'work': {'coverage': 'unknown'}, 'unknown': ['observation_pending']}, 'unknown'),
    (9, {'work': {'wake': 'unknown'}}, 'unknown'),
    (10, {'episode': {'outcome': 'interrupted'}}, 'attention'),
    (10, {'faults': [{'code': 'model_mismatch', 'detail': 'asked for one model, got another'}]}, 'attention'),
    (11, {'process': {'state': 'absent'}}, 'done'),
]


def _card_with(changes):
    built = neon_card(**{key: value for key, value in changes.items() if key not in ('writer', 'format')})
    for key in ('writer', 'format'):
        if key in changes:
            built[key] = changes[key]
    return built


@pytest.mark.parametrize('rule,changes,expected', PHASE_RULES)
def test_each_phase_rule(rule, changes, expected):
    card = _card_with(changes)
    assert sc._phase(card) == (expected, rule)
    assert sc.phase(card) == expected in sc.PHASES
    assert bool(sc.phase_reasons(card)) is (expected != 'done')
    assert all(isinstance(line, str) and line for line in sc.phase_reasons(card))


def test_first_match_wins():
    card = neon_card(turn={'state': 'in_progress'}, work={'recovery': True})
    assert sc._phase(card) == ('running', 4)  # rule 4 before 5 and 7: a running turn is read first


@pytest.mark.parametrize('turn', ['in_progress', 'unknown'])
def test_p2_rev24_an_absent_owner_is_attention_never_running(turn):
    """H2.3: P2 rev 2.4 §3.3 rules 4, 6 and 7 restore the gone owner's attention reading."""
    card = neon_card(process={'state': 'absent'}, turn={'state': turn})
    assert sc.phase(card) == 'attention'
    assert sc.phase_reasons(card)


@pytest.mark.parametrize('mode', ['forced', 'final'])
def test_p2_rev24_witnessed_nonready_and_unknown_owners_admit_the_terminal_act(mode):
    """Admission does not signal: close_task confirms the witness at the act's instant."""
    for state in ('starting', 'draining', 'unknown'):
        assert sc.may_close(neon_card(process={'state': state, 'ready': False}), mode=mode)['ok']
    assert sc.may_close(neon_card(process={'state': 'starting', 'witness': None}), mode=mode)['code'] == 'not_ready'
    assert sc.may_close(neon_card(process={'state': 'absent'}), mode=mode)['code'] == 'gone'
    assert sc.may_close(neon_card(process={'state': 'unknown'}), mode='operator')['code'] == 'owner_uncertain'


def test_p2_rev24_collection_bounds_and_unknown_class_grace():
    assert sc.GRACE['unknown'] == 10800
    assert sc.FINAL_S == 172800
    assert sc.PAST_GRACE_SLACK == 300
    for code in ('pending_input', 'not_ready', 'own_turn'):
        assert sc.collection_bound(neon_card(), code) == sc.QUIET
    assert sc.collection_bound(neon_card(turn={'state': 'in_progress'}), 'own_turn') == sc.STALL_BUSY == 10800
    for code in ('wake_due', 'retry'):
        assert sc.collection_bound(neon_card(), code) == sc.STALL_BUSY
    assert sc.collection_bound(neon_card(), 'advisory') == sc.GRACE['job']
    assert sc.collection_bound(neon_card(), 'schedule') is None
    own_item = sc.item(AGY, 1, 'self_started_turn', raised_at=1.0)
    assert sc.collection_bound(neon_card(items=[own_item]), 'own_turn') is None
    unknown = neon_card(lifetime_class='unknown')
    assert sc.may_close(unknown, mode='automatic', now_mono=10900, boot_id=BOOT)['ok']


def test_p2_rev26_phase_rules_reasons_and_collection_bounds():
    """Preserve the existing phase and collection-bound behavior under its sole canonical name."""
    assert sc._phase(neon_card(process={'state': 'unknown'}, turn={'state': 'in_progress'})) == ('unknown', 6)
    assert 'process ownership is unknown' in sc.phase_reasons(
        neon_card(process={'state': 'unknown'}, turn={'state': 'in_progress'}))
    assert 'the process closed without completing an episode' in sc.phase_reasons(
        neon_card(process={'state': 'absent'}, episode={'state': 'none', 'input': None, 'outcome': None}))
    for work in ({'running': 1}, {'wake': 'pending'}, {'native_idle': False}):
        card = neon_card(process={'state': 'absent'}, work=work)
        assert sc._phase(card) == ('attention', 7)
        assert 'the process closed with background work or a wake unfinished' in sc.phase_reasons(card)
    for work in ({'coverage': 'unknown'}, {'wake': 'unknown'}):
        card = neon_card(process={'state': 'absent'}, work=work)
        assert sc._phase(card) == ('attention', 7)
        assert 'the process closed with unproved work coverage' in sc.phase_reasons(card)
    pending_obs = neon_card(process={'state': 'absent'}, work={'coverage': 'unknown'},
                            unknown=['observation', 'observation_pending'])
    assert sc._phase(pending_obs) == ('unknown', 9)
    # Collection bound: STALL_BUSY while a turn or background work is active; QUIET otherwise.
    for busy_changes in ({'turn': {'state': 'in_progress'}}, {'work': {'running': 1}},
                         {'work': {'wake': 'pending'}}, {'work': {'native_idle': False}}):
        assert sc.collection_bound(neon_card(episode={'state': 'open'}, **busy_changes), 'own_turn') == sc.STALL_BUSY
    assert sc.collection_bound(neon_card(episode={'state': 'open'}), 'own_turn') == sc.QUIET
    assert sc.collection_bound(neon_card(turn={'state': 'unknown'}), 'own_turn') == sc.QUIET
    own_item = sc.item(AGY, 1, 'self_started_turn', raised_at=1.0)
    assert sc.collection_bound(neon_card(items=[own_item], turn={'state': 'in_progress'}), 'own_turn') is None
    assert sc.collection_bound(neon_card(items=[own_item], work={'running': 1}), 'own_turn') is None
    # Post-turn native_idle=None routes through unchanged may_close rule 8 -> wake_due -> STALL_BUSY (§4.8/§4.8.1).
    post_turn_unknown_idle = neon_card(work={'native_idle': None, 'coverage': 'unknown', 'wake': 'none', 'running': 0})
    assert sc.may_close(post_turn_unknown_idle, mode='operator')['code'] == 'wake_due'
    assert sc.collection_bound(post_turn_unknown_idle, 'wake_due') == sc.STALL_BUSY


# --------------------------------------------------------------------------------------------- the predicates (§3.3)

SEND_RULES = [
    ({'forgotten': {'at': 1.0, 'decider': None}}, 'forgotten', False),
    ({'close': {'state': 'closing'}}, 'closing', False),
    ({'writer': {'behind': True}}, 'unknown', False),
    ({'process': {'state': 'absent'}}, 'account_unknown', False),
    ({'process': {'state': 'absent'}, 'account': {'identity': 'a' * 16, 'label': 'neon:personal'}}, None, True),
    ({'runtime': 'claude', 'process': {'state': 'absent'}}, None, True),
    ({'process': {'state': 'starting'}}, 'not_ready', False),
    ({'process': {'state': 'draining'}}, 'not_ready', False),
    ({'process': {'ready': False}}, 'not_ready', False),
    ({'turn': {'state': 'in_progress'}}, 'own_turn', False),
    ({'turn': {'state': 'unknown'}}, 'unknown', False),
    ({'episode': {'state': 'open'}}, 'episode_open', False),
    ({'work': {'pending_inputs': 1}}, 'pending_input', False),
    ({'work': {'wake': 'pending'}}, 'wake_due', False),
    ({'work': {'retry': True}}, 'retry', False),
    ({'work': {'wake': 'unknown'}}, 'unknown', False),
    ({'work': {'running': 3, 'native_idle': False}}, None, False),  # background tasks admit a Send
]


@pytest.mark.parametrize('changes,code,resume', SEND_RULES)
def test_may_send_codes(changes, code, resume):
    answer = sc.may_send(_card_with(changes))
    assert answer == {'ok': code is None, 'code': code, 'resume': resume}
    assert code is None or code in sc.SEND_CODES


def test_may_send_without_only_if_idle_admits_a_busy_turn():
    busy = neon_card(turn={'state': 'in_progress'})
    assert sc.may_send(busy, only_if_idle=False) == {'ok': True, 'code': None, 'resume': False}
    for work, code in (({'pending_inputs': 1}, 'pending_input'),
                       ({'wake': 'pending'}, 'wake_due'), ({'retry': True}, 'retry')):
        assert sc.may_send(neon_card(turn={'state': 'in_progress'}, work=work), only_if_idle=False)['code'] == code
    assert sc.may_send(neon_card(process={'state': 'starting'}), only_if_idle=False)['code'] == 'not_ready'


CLOSE_RULES = [
    (0, {'writer': {'stalled': True}}, 'card_behind'),
    (1, {'forgotten': {'at': 1.0, 'decider': None}}, 'gone'),
    (1, {'process': {'state': 'none'}}, 'gone'),
    (2, {'close': {'state': 'closed'}}, 'closing'),
    (3, {'process': {'state': 'unknown'}}, 'owner_uncertain'),
    (4, {'process': {'state': 'draining'}}, 'not_ready'),
    (6, {'turn': {'state': 'unknown'}}, 'own_turn'),
    (7, {'work': {'recovery': True}}, 'pending_input'),
    (8, {'work': {'native_idle': None}}, 'wake_due'),
    (8, {'work': {'wake': 'unknown'}}, 'wake_due'),
    (9, {'work': {'retry': True}}, 'retry'),
    (10, {'work': {'coverage': 'unknown'}}, 'work_unknown'),
    (11, {'schedule': {'calls': [{'key': 'transcript:1:0', 'generation': 1, 'source': 'transcript'}]}}, 'schedule'),
    (12, {'schedule': {'coverage': 'unknown'}}, 'schedule_unknown'),
    (14, {'work': {'advisories': ['settings_mismatch']}}, 'advisory'),
    ('15a', {'episode': {'state': 'none', 'input': None, 'outcome': None}}, 'never_started'),
    (16, {'holds': [sc.hold('stays', 'item:3', admitted_at=1.0, admitted_by=sc.decider('watch_seat', 'item:3'))]},
     'held'),
    (18, {'settled_since': None}, 'not_settled'),
    (18, {'settled_since': {'mono': 100.0, 'boot_id': 'an earlier boot', 'at': 1.0}}, 'not_settled'),
]


@pytest.mark.parametrize('rule,changes,code', CLOSE_RULES)
def test_may_close_codes(rule, changes, code):
    card = _card_with(changes)
    answer = sc.may_close(card, mode='automatic', now_mono=100.0 + 10 ** 6, boot_id=BOOT)
    assert answer == {'ok': False, 'code': code, 'eligible_at': None}
    assert code in sc.CLOSE_CODES


def test_may_close_by_mode():
    settled = neon_card()
    assert sc.may_close(settled, mode='automatic', now_mono=100.0 + 900, boot_id=BOOT)['ok'] is True
    advisory = neon_card(work={'advisories': ['pending_control_requests']})
    assert sc.may_close(advisory, mode='operator') == {'ok': True, 'code': None, 'eligible_at': None}
    busy = neon_card(turn={'state': 'in_progress'}, work={'pending_inputs': 2})
    assert sc.may_close(busy, mode='forced')['ok'] is True        # rule 5: past the readiness rules only
    assert sc.may_close(busy, mode='operator')['code'] == 'own_turn'
    assert sc.may_close(neon_card(process={'state': 'starting'}), mode='forced')['ok']  # P2 rev 2.4: witnessed
    held = neon_card(holds=[sc.hold('tenure', 'role:watch', admitted_at=1.0, admitted_by=sc.decider('keeper'))])
    assert sc.may_close(held, mode='operator')['ok'] is True       # a hold binds the collector only
    with pytest.raises(ValueError):
        sc.may_close(settled, mode='automatic')                     # every time is a parameter
    with pytest.raises(ValueError):
        sc.may_close(settled, mode='eventually')


@pytest.mark.parametrize('lifetime,grace', sorted(sc.GRACE.items()))
def test_the_grace_by_class_and_the_collectors_epoch(lifetime, grace):
    card = neon_card(lifetime_class=lifetime, episode={'state': 'closed'})
    before = sc.may_close(card, mode='automatic', now_mono=100.0 + grace - 0.5, boot_id=BOOT)
    assert before == {'ok': False, 'code': 'grace', 'eligible_at': 100.0 + grace}
    assert sc.may_close(card, mode='automatic', now_mono=100.0 + grace, boot_id=BOOT)['ok'] is True
    # Rule 19's floor: no grace counts from before the collector's epoch, whatever span a record restores.
    floored = sc.may_close(card, mode='automatic', now_mono=100.0 + grace, boot_id=BOOT, not_before=500.0)
    assert floored == {'ok': False, 'code': 'grace', 'eligible_at': 500.0 + grace}


def test_a_never_started_manager_is_closed_at_its_grace():
    manager = neon_card(lifetime_class='manager', episode={'state': 'none', 'input': None, 'outcome': None})
    assert sc.may_close(manager, mode='automatic', now_mono=100.0 + 10800, boot_id=BOOT)['ok'] is True


def test_a_released_hold_no_longer_holds():
    released = sc.hold('base', 'retained base', admitted_at=1.0, admitted_by=sc.decider('keeper'),
                       released={'at': 2.0, 'decider': sc.decider('session', CC, attested=True)})
    assert sc.may_close(neon_card(holds=[released]), mode='automatic', now_mono=10 ** 6, boot_id=BOOT)['ok'] is True
    assert sc.settled(neon_card(holds=[released])) is True


SOCKET_ROWS = [
    ({}, False),
    ({'writer': {'stalled': True}}, True),
    ({'forgotten': {'at': 1.0, 'decider': None}}, False),
    ({'process': {'state': 'absent', 'absence_proved': True}, 'episode': {'state': 'open'}}, False),
    ({'process': {'state': 'absent', 'absence_proved': False}}, True),
    ({'process': {'state': 'unknown'}}, True),
    ({'process': {'state': 'starting'}}, False),
    ({'turn': {'state': 'in_progress'}}, True),
    ({'episode': {'state': 'open'}}, True),
    ({'work': {'pending_inputs': 1}}, True),
    ({'work': {'running': 1}}, True),
    ({'work': {'wake': 'pending'}}, True),
    ({'work': {'coverage': 'unknown'}}, True),
    ({'schedule': {'calls': [{'key': 'hook:x', 'generation': 1, 'source': 'hook'}]}}, False),
]


@pytest.mark.parametrize('changes,occupied', SOCKET_ROWS)
def test_socket_occupied(changes, occupied):
    assert sc.socket_occupied(_card_with(changes)) is occupied


def test_an_opencode_session_occupies_its_socket_only_while_it_works():
    assert sc.socket_occupied(opencode_card()) is False                         # process.state none, idle, empty
    assert sc.socket_occupied(opencode_card(work={'running': 1})) is True       # a running shell


SETTLED_BREAKERS = [
    {'process': {'state': 'starting'}}, {'process': {'ready': False}}, {'turn': {'state': 'unknown'}},
    {'episode': {'state': 'open'}}, {'episode': {'state': 'unknown'}}, {'work': {'coverage': 'unknown'}},
    {'work': {'running': 1}}, {'work': {'wake': 'pending'}}, {'work': {'pending_inputs': 1}},
    {'work': {'retry': True}}, {'work': {'recovery': True}}, {'work': {'native_idle': None}},
    {'work': {'advisories': ['setting_control_pending']}}, {'close': {'state': 'closing'}},
    {'forgotten': {'at': 1.0, 'decider': None}},
    {'holds': [sc.hold('stays', 'item:1', admitted_at=1.0, admitted_by=sc.decider('watch_seat', 'item:1'))]},
]


def test_settled_and_each_clause():
    assert sc.settled(neon_card()) is True
    assert sc.settled(neon_card(episode={'state': 'none', 'input': None, 'outcome': None})) is True
    for changes in SETTLED_BREAKERS:
        assert sc.settled(neon_card(**changes)) is False, changes
    assert sc.settled({'format': 'card/0'}) is False


# ----------------------------------------------------------------------------------------- the shapes (§3.4) and C

def test_the_decider():
    assert sc.decider('collector', 'grace:job:900', attested=True) == {
        'kind': 'collector', 'ref': 'grace:job:900', 'attested': True}
    assert sc.decider('session', 7) == {'kind': 'session', 'ref': 7, 'attested': False}
    for bad in (('nobody', None), ('dan', ''), ('dan', 'two\nlines'), ('dan', 'x' * 201), ('dan', True),
                ('dan', {'ref': 1})):
        with pytest.raises(ValueError):
            sc.decider(*bad)
    with pytest.raises(ValueError):
        sc.decider('dan', attested='yes')


def test_the_item_and_its_one_disposition():
    raised = sc.item(AGY, 1, 'collection_refused', subtype='no_settings_readback',
                     raised_at=10.0, detail={'pid': 1})
    assert raised == {'key': [AGY, 1, {'code': 'collection_refused', 'subtype': 'no_settings_readback'}],
                      'reason': {'code': 'collection_refused', 'subtype': 'no_settings_readback', 'detail': None},
                      'raised_at': 10.0, 'detail': {'pid': 1}, 'disposed': None}
    ended = sc.end_item(raised, at=20.0)
    assert ended['disposed'] == {'by': {'kind': 'collector', 'ref': 'cause_gone', 'attested': True},
                                 'how': 'cause_gone', 'at': 20.0}
    assert raised['disposed'] is None
    for bad in (dict(subject='', generation=1, reason='work_unknown'), dict(subject=AGY, generation='1',
                reason='work_unknown'), dict(subject=AGY, generation=1, reason='Work Unknown')):
        with pytest.raises(ValueError):
            sc.item(**bad, raised_at=1.0)
    with pytest.raises(ValueError):
        sc.item(AGY, 1, 'work_unknown', raised_at=1.0, detail={'text': 'x' * 3000})
    with pytest.raises(ValueError):
        sc.card(**_merge(NEON_BASE, {'items': [{**raised, 'disposed': {'how': 'dismissed', 'at': 1.0}}]}))


def test_at_most_one_open_item_per_key():
    first = sc.item(AGY, 1, 'work_unknown', raised_at=1.0)
    items = sc.add_item([], first)
    assert sc.add_item(items, sc.item(AGY, 1, 'work_unknown', raised_at=2.0)) == items
    items = [sc.end_item(first, at=3.0)]
    again = sc.add_item(items, sc.item(AGY, 1, 'work_unknown', raised_at=4.0))
    assert [row['raised_at'] for row in again] == [1.0, 4.0]  # a cause that returns raises a new item


def test_the_hold():
    held = sc.hold('stays', 'item:4', admitted_at=5.0, admitted_by=sc.decider('watch_seat', 'item:4'), expiry=99.0)
    assert held == {'class': 'stays', 'ref': 'item:4', 'expiry': 99.0, 'admitted_at': 5.0,
                    'admitted_by': {'kind': 'watch_seat', 'ref': 'item:4', 'attested': False}, 'released': None}
    for bad in (dict(hold_class='watch', ref='x'), dict(hold_class='tenure', ref=None),
                dict(hold_class='tenure', ref='x', expiry='tomorrow')):
        with pytest.raises(ValueError):
            sc.hold(**bad, admitted_at=1.0, admitted_by=sc.decider('keeper'))


@pytest.mark.parametrize('labels,role,expected', [
    ({'lifetime_class': 'standing', 'kind': 'helper'}, None, 'standing'),
    ({'lifetime_class': 'standing', 'kind': 'desk'}, 'worker', 'standing'),
    ({'lifetime_class': 'eternal', 'kind': 'helper'}, None, 'job'),
    ({}, 'Manager', 'manager'),
    ({'kind': 'conductor'}, None, 'conductor'),
    ({'standing_role': 'conductor'}, None, 'conductor'),
    ({'standing_role': 'watch'}, None, 'standing'),
    ({'kind': 'warm'}, None, 'base'),
    ({'kind': 'fork'}, None, 'job'),
    ({'kind': 'desk', 'memory_role': 'desk'}, 'worker', 'job'),
    ({}, 'worker', 'unknown'),
    ({'quick': True}, None, 'job'),
    ({'quick': 'true', 'title': 'A quick helper'}, None, 'unknown'),
    ({'title': 'Conductor 3 of a program'}, None, 'unknown'),  # never a title
    ({'title': 'Desk-423'}, 'worker', 'unknown'),
])
def test_rule_c(labels, role, expected):
    assert sc.lifetime_class(labels, role) == expected


# -------------------------------------------------------------------------------------------- the format (§3.2)

def test_every_key_is_present_and_unstated_facts_read_unknown():
    bare = sc.card(id=AGY, runtime='neon', store=STORE)
    assert set(bare) == {'format', 'id', 'runtime', 'native_id', 'generation', 'class', 'identity', 'labels',
                         'account', 'process', 'turn', 'episode', 'work', 'schedule', 'settled_since', 'close',
                         'holds', 'items', 'faults', 'forgotten', 'unknown', 'store', 'version', 'updated_at'}
    assert bare['unknown'] == ['owner', 'turn', 'episode', 'work_coverage', 'wake', 'schedule_coverage']
    assert (sc.phase(bare), sc.settled(bare), sc.socket_occupied(bare)) == ('unknown', False, True)
    assert sc.may_close(bare, mode='operator')['code'] == 'owner_uncertain'
    assert json.loads(json.dumps(bare)) == bare
    assert neon_card()['unknown'] == []
    assert 'writer' not in neon_card()


def test_vocabularies_are_checked():
    for groups in ({'process': {'state': 'zombie'}}, {'turn': {'state': 'busy'}}, {'work': {'wake': 'soon'}},
                   {'close': {'finished_by': 'luck'}}, {'runtime': 'gpt'}, {'lifetime_class': 'forever'},
                   {'store': {'kind': 'disk'}}, {'work': {'advisories': 'settings_mismatch'}}):
        with pytest.raises(ValueError):
            sc.card(**_merge(NEON_BASE, groups))


def test_lists_are_capped_with_their_full_length():
    tasks = [{**TASK, 'id': f'task {n}'} for n in range(25)]
    calls = [{'key': f'hook:{n}', 'generation': 1, 'source': 'hook'} for n in range(21)]
    holds = [sc.hold('stays', f'item:{n}', admitted_at=float(n), admitted_by=sc.decider('watch_seat'))
             for n in range(22)]
    items = [sc.end_item(sc.item(AGY, 1, 'work_unknown', subtype=f'x{n}', raised_at=float(n)),
                         at=float(n) + 0.5)
             for n in range(30)] + [sc.item(AGY, 1, 'owner_uncertain', subtype=f'x{n}', raised_at=100.0 + n)
                                    for n in range(5)]
    built = neon_card(work={'tasks': tasks, 'running': 25}, schedule={'calls': calls}, holds=holds, items=items)
    assert (len(built['work']['tasks']), built['work']['tasks_count']) == (20, 25)
    assert (len(built['schedule']['calls']), built['schedule']['calls_count']) == (20, 21)
    assert (len(built['holds']), built['holds_count']) == (20, 22)
    assert (len(built['items']), built['items_count']) == (32, 35)
    kept = [(row['reason']['code'], row['reason']['subtype']) for row in built['items']]
    assert all(('owner_uncertain', f'x{n}') in kept for n in range(5))          # open items are kept
    assert not any(('work_unknown', f'x{n}') in kept for n in range(3))        # the oldest ended go first
    assert 'tasks_count' not in neon_card()['work']


def test_a_card_is_at_most_16_kib():
    detail = {'text': 'x' * 1900}
    ended = [sc.end_item(sc.item(AGY, 1, 'work_unknown', subtype=f'x{n}', raised_at=float(n), detail=detail),
                         at=n + 0.5)
             for n in range(12)]
    built = neon_card(items=ended)
    assert len(json.dumps(built, ensure_ascii=False, separators=(',', ':')).encode()) <= sc.CARD_MAX_BYTES
    assert built['items_count'] == 12 and len(built['items']) < 12
    assert [row['raised_at'] for row in built['items']] == sorted(row['raised_at'] for row in built['items'])
    assert built['items'][-1]['raised_at'] == 11.0                               # the newest history stays
    opened = [sc.item(AGY, 1, 'work_unknown', subtype=f'x{n}', raised_at=float(n), detail=detail)
              for n in range(12)]
    with pytest.raises(ValueError):
        neon_card(items=opened)                                                  # open causes are never shed
    long_fault = neon_card(faults=[{'code': 'terminal_error', 'detail': 'y' * 5000}])
    assert len(long_fault['faults'][0]['detail'].encode()) <= sc.DETAIL_MAX_BYTES


# ------------------------------------------------------------------------------------- the adapters (§3.5, FA-5.2)

def _claude_row(card1=None, **columns):
    body = {'id': CC, 'role': 'worker', 'agent': 'quick-opus55-xhigh', 'program': '[ap:FIXTUR]', 'socket': None,
            'parent': None, 'labels': {'kind': 'helper'}, 'native_uuid': 'native-1', 'generation': 2}
    if card1 is not None:
        body['card1'] = card1
    return {'sid': 'native-1', 'version': 41, 'record_rowid': 9, 'session_rowid': 9, 'resident': 1,
            'settled_at': 1796610100.0, 'card': json.dumps(body), **columns}


def test_from_claude_row():
    card1 = sc.card(**_merge(NEON_BASE, {'id': CC, 'runtime': 'claude', 'store': {'kind': 'host_claude'}}))
    read = sc.from_claude_row(_claude_row(card1), store_identity='catalog token')
    assert read['version'] == 41 and read['store'] == {'kind': 'host_claude', 'identity': 'catalog token'}
    assert read['settled_since'] == {**SPAN, 'at': 1796610100.0}
    assert read['writer'] == {'tick_age_ms': None, 'stalled': False, 'behind': False}
    assert sc.phase(read) == 'done'
    gone_live = sc.from_claude_row(_claude_row(card1, resident=0, settled_at=None), store_identity='t')
    assert gone_live['process']['state'] == 'unknown' and 'owner' in gone_live['unknown']
    assert gone_live['settled_since'] is None
    missing = sc.from_claude_row(_claude_row(None), store_identity='t')
    assert (missing['id'], missing['class'], missing['identity']['agent']) == (CC, 'job', 'quick-opus55-xhigh')
    assert 'card1_missing' in missing['unknown'] and missing['writer']['behind'] is False
    assert sc.phase(missing) == 'unknown' and sc.may_close(missing, mode='forced')['ok']  # rev 2.4 rule 3


@pytest.mark.parametrize('stale', [False, True])
def test_flat_claude_rows_keep_currency_and_answer_time_writer(stale):
    card1 = sc.card(**_merge(NEON_BASE, {'id': CC, 'runtime': 'claude', 'store': {'kind': 'host_claude'}}))
    stored = _claude_row(card1, session_rowid=10 if stale else 9)
    flat = {**json.loads(stored['card']), **{key: value for key, value in stored.items() if key != 'card'}}
    writer = {'tick_age_ms': 10001.0, 'stalled': True}
    stored['writer'] = flat['writer'] = writer
    before = copy.deepcopy((stored, flat))
    first = sc.from_claude_row(stored, store_identity='catalog')
    assert first == sc.from_claude_row(flat, store_identity='catalog')
    assert first['writer'] == {**writer, 'behind': stale}
    assert sc.phase(first) == 'unknown'
    assert (stored, flat) == before


@pytest.mark.parametrize('pending,card_version', [(False, 12), (False, 11), (True, None)])
def test_neon_adapter_keeps_answer_time_writer_even_while_behind(pending, card_version):
    body = {'execution_id': AGY, 'card1': neon_card(),
            'writer': {'tick_age_ms': 10001.0, 'stalled': True}}
    before = copy.deepcopy(body)
    read = sc.from_neon_body(body, version=12, card_version=card_version, card_pending=pending, store_identity='s')
    assert read['writer'] == {**body['writer'], 'behind': pending or card_version < 12}
    assert sc.phase(read) == 'unknown' and body == before


@pytest.mark.parametrize('columns', [{'session_rowid': 10}, {'session_rowid': None}])
def test_a_claude_card_behind_its_record_keeps_only_its_levels(columns):
    stays = sc.hold('stays', 'item:2', admitted_at=1.0, admitted_by=sc.decider('watch_seat', 'item:2'))
    open_item = sc.item(CC, 2, 'work_unknown', raised_at=3.0)
    card1 = sc.card(**_merge(NEON_BASE, {'id': CC, 'runtime': 'claude', 'store': {'kind': 'host_claude'},
                                         'holds': [stays], 'items': [open_item]}))
    read = sc.from_claude_row(_claude_row(card1, **columns), store_identity='t')
    assert read['writer']['behind'] is True and 'card_stale' in read['unknown']
    assert (read['holds'], read['items']) == ([stays], [open_item])
    assert all(read[group][key] == 'unknown' for group, key in (('process', 'state'), ('turn', 'state'),
               ('episode', 'state'), ('work', 'coverage'), ('schedule', 'coverage')))
    assert (sc.phase(read), sc.may_close(read, mode='forced')['code'], sc.may_send(read)['code'],
            sc.socket_occupied(read)) == ('unknown', 'card_behind', 'unknown', True)


def test_from_neon_body():
    stays = sc.hold('stays', 'item:5', admitted_at=1.0, admitted_by=sc.decider('watch_seat', 'item:5'))
    card1 = neon_card(holds=[stays])
    body = {'id': AGY, 'execution_id': AGY, 'role': 'worker', 'agent': 'quick-neon-xhigh', 'program': '[ap:FIXTUR]',
            'socket': '[ap:SOCKET]', 'parent': CC, 'labels': {'kind': 'helper'}, 'native_session_id': 'n-1',
            'generation': 1, 'card1': card1}
    current = sc.from_neon_body(body, version=12, card_version=12, card_pending=False, store_identity='s1')
    assert current['version'] == 12 and current['store'] == {'kind': 'host_neon', 'identity': 's1'}
    assert sc.phase(current) == 'done' and current['writer']['behind'] is False
    stale = sc.from_neon_body(body, version=13, card_version=12, card_pending=False, store_identity='s1')
    assert stale['writer']['behind'] is True and stale['holds'] == [stays] and stale['version'] == 13
    assert stale['process']['state'] == 'unknown'                                # no stale state field survives
    pending = sc.from_neon_body({'id': AGY, 'labels': {'kind': 'helper'}}, version=13, card_version=None,
                                card_pending=True, store_identity='s1')
    assert pending['writer']['behind'] is True and pending['holds'] == [] and 'card_pending' in pending['unknown']
    for behind in (stale, pending):
        assert (sc.phase(behind), sc.may_close(behind, mode='automatic', now_mono=10.0 ** 7, boot_id=BOOT)['code'],
                sc.may_send(behind)['code']) == ('unknown', 'card_behind', 'unknown')
    no_card1 = sc.from_neon_body({k: v for k, v in body.items() if k != 'card1'}, version=12, card_version=12,
                                 card_pending=False, store_identity='s1')
    assert sc.phase(no_card1) == 'unknown' and no_card1['writer']['behind'] is False
    assert no_card1['class'] == 'job' and no_card1['identity']['parent'] == CC


def test_from_meta_row():
    card1 = opencode_card()
    row = {'id': OC, 'program': '[ap:FIXTUR]', 'socket': '[ap:SOCKET]', 'parent': None, 'role': 'worker',
           'version': 88, 'facts': json.dumps({'card1': card1, 'agent': 'build'})}
    read = sc.from_meta_row(row, index_identity='index 1')
    assert read['version'] == 88 and read['store'] == {'kind': 'engine', 'identity': 'index 1'}
    assert sc.phase(read) == 'done'
    bare = sc.from_meta_row({**row, 'facts': json.dumps({'agent': 'build'})}, index_identity='index 1')
    assert (sc.phase(bare), bare['runtime'], bare['identity']['agent']) == ('unknown', 'opencode', 'build')
    assert sc.from_meta_row({**row, 'facts': 'not json'}, index_identity='i')['unknown'][-1] == 'card1_missing'


def test_adapters_never_change_what_they_read():
    card1 = neon_card()
    body = {'id': AGY, 'card1': card1}
    kept = copy.deepcopy(body)
    sc.from_neon_body(body, version=2, card_version=1, card_pending=False, store_identity='s')
    sc.from_neon_body(body, version=1, card_version=1, card_pending=False, store_identity='s')
    assert body == kept


def test_n1_idle_blocker_delegates_to_card1_and_native_has_no_duplicate():
    """P2 §4.13 N1: antigravity.idle_blocker delegates to session_card.may_send / may_close; Native.idle_blocker is gone."""
    from claude_headless import antigravity
    assert not hasattr(antigravity.Native, 'idle_blocker')
    base = execution(
        last_input_uuid=MID, turned_generation=1,
        schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0}, schedule_denied=[])
    assert idle_blocker(base) is None and idle_blocker(base, include_tasks=True) is None
    assert idle_blocker(base, process_exited=True)[0] == 'not_ready'
    assert idle_blocker(base, include_tasks=True, process_exited=True)[0] == 'not_ready'
    # Empty/missing record never raises ValueError from card/1's id check.
    assert idle_blocker({})[0] == 'not_ready'
    assert idle_blocker({}, include_tasks=True)[0] == 'owner_uncertain'
    # Background wait with Stop(fullyIdle=False) leaves wake_pending=None: Send still admits; close stays fail-closed.
    bg_wait = execution(
        last_input_uuid=MID, turned_generation=1, fully_idle=False, wake_pending=None,
        tasks={'coverage': 'complete', 'items': [{'id': 't1'}]},
        schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0}, schedule_denied=[])
    assert idle_blocker(bg_wait) is None
    assert idle_blocker(bg_wait, include_tasks=True)[0] == 'wake_due'


def test_may_send_bg_wait_m9a_and_m9b(monkeypatch):
    """P2 H4.1 §3.3 rules 5, 5a, 5b, 6-10: Neon idle-turn background wait with open episode under M9-A vs M9-B,
    wedged open episode (episode_open), unconsumed input (pending_input), unknown turn (rule 5a), and Claude bg wait.

    Fails if may_send collapses idle-turn open episodes to own_turn, omits bg_rpc_open under M9-B, omits episode_open
    for wedged RPCs without background work, skips wake_due/retry during an M9-A bg wait, or weakens may_close/phase.
    """
    bg_open = neon_card(
        turn={'state': 'idle'},
        episode={'state': 'open', 'input': MID, 'outcome': None, 'consumed': True},
        work={'running': 1, 'native_idle': False, 'pending_inputs': 1, 'unconsumed_inputs': 0,
              'wake': 'none', 'retry': False, 'coverage': 'complete'},
    )
    # Default module flag is now True per [ap:OA9HAW] decisions 1-2; explicit False still refuses bg_rpc_open.
    assert sc.NEON_BG_PROMPT_SUPPORTED is True
    assert sc.may_send(bg_open, only_if_idle=True) == {
        'ok': True, 'code': None, 'resume': False}
    # M9-A admits idle-turn Neon background waits while may_close and phase remain conservative.
    assert sc.may_send(bg_open, only_if_idle=True, bg_prompt_supported=True) == {
        'ok': True, 'code': None, 'resume': False}
    assert sc.may_close(bg_open, mode='operator')['code'] == 'own_turn'
    assert sc.phase(bg_open) == 'waiting'
    assert sc.settled(bg_open) is False

    # Explicit bg_prompt_supported=False refuses truthfully with bg_rpc_open (never own_turn).
    assert sc.may_send(bg_open, only_if_idle=True, bg_prompt_supported=False) == {
        'ok': False, 'code': 'bg_rpc_open', 'resume': False}

    # Dynamic lookup of module-level NEON_BG_PROMPT_SUPPORTED when bg_prompt_supported is omitted.
    monkeypatch.setattr(sc, 'NEON_BG_PROMPT_SUPPORTED', False)
    assert sc.may_send(bg_open, only_if_idle=True)['code'] == 'bg_rpc_open'
    monkeypatch.setattr(sc, 'NEON_BG_PROMPT_SUPPORTED', True)
    assert sc.may_send(bg_open, only_if_idle=True)['ok'] is True

    # Open episode with native_idle=False alone (running=0) still counts as background wait.
    bg_non_idle = neon_card(
        turn={'state': 'idle'},
        episode={'state': 'open', 'input': MID, 'outcome': None, 'consumed': True},
        work={'running': 0, 'native_idle': False, 'pending_inputs': 1, 'unconsumed_inputs': 0,
              'wake': 'none', 'retry': False, 'coverage': 'unknown'},
    )
    assert sc.may_send(bg_non_idle, only_if_idle=True, bg_prompt_supported=True)['ok'] is True
    assert sc.may_send(bg_non_idle, only_if_idle=True, bg_prompt_supported=False)['code'] == 'bg_rpc_open'

    # Wedged open episode with NO background work refuses episode_open under BOTH M9-A and M9-B.
    wedged = neon_card(
        turn={'state': 'idle'},
        episode={'state': 'open', 'input': MID, 'outcome': None, 'consumed': True},
        work={'running': 0, 'native_idle': True, 'pending_inputs': 1, 'unconsumed_inputs': 0,
              'wake': 'none', 'retry': False, 'coverage': 'complete'},
    )
    assert sc.may_send(wedged, only_if_idle=True, bg_prompt_supported=True)['code'] == 'episode_open'
    assert sc.may_send(wedged, only_if_idle=True, bg_prompt_supported=False)['code'] == 'episode_open'

    # Unconsumed input in an open episode refuses pending_input under BOTH M9-A and M9-B.
    unconsumed = neon_card(
        turn={'state': 'idle'},
        episode={'state': 'open', 'input': MID, 'outcome': None, 'consumed': False},
        work={'running': 1, 'native_idle': False, 'pending_inputs': 1, 'unconsumed_inputs': 1,
              'wake': 'none', 'retry': False, 'coverage': 'complete'},
    )
    assert sc.may_send(unconsumed, only_if_idle=True, bg_prompt_supported=True)['code'] == 'pending_input'
    assert sc.may_send(unconsumed, only_if_idle=True, bg_prompt_supported=False)['code'] == 'pending_input'

    # Rules 7/8/9 still apply on M9-A bg waits.
    assert sc.may_send(
        _card_with({'episode': {'state': 'open', 'consumed': True},
                    'work': {'running': 1, 'native_idle': False, 'pending_inputs': 1,
                             'unconsumed_inputs': 0, 'wake': 'pending'}}),
        only_if_idle=True, bg_prompt_supported=True)['code'] == 'wake_due'
    assert sc.may_send(
        _card_with({'episode': {'state': 'open', 'consumed': True},
                    'work': {'running': 1, 'native_idle': False, 'pending_inputs': 1,
                             'unconsumed_inputs': 0, 'retry': True}}),
        only_if_idle=True, bg_prompt_supported=True)['code'] == 'retry'

    # Rule 5a: unknown turn state returns unknown (never own_turn).
    assert sc.may_send(neon_card(turn={'state': 'unknown'}), only_if_idle=True)['code'] == 'unknown'

    # Claude idle-turn background wait admits regardless of NEON_BG_PROMPT_SUPPORTED.
    claude_bg = claude_card({**copy.deepcopy(CLAUDE_BASE), 'primary_turn_open': False,
                             'native_session_state': 'running',
                             'background_tasks': {'t1': {'status': 'running'}}}, live=(1, None, 0, None))
    assert claude_bg['turn']['state'] == 'idle'
    assert sc.may_send(claude_bg, only_if_idle=True, bg_prompt_supported=False)['ok'] is True
    assert sc.may_send(claude_bg, only_if_idle=True, bg_prompt_supported=True)['ok'] is True


def test_legacy_card_without_unconsumed_inputs_fails_closed():
    """P2 H4.1 §3.2/§3.3/§3.5 (C2/C6): a pre-H4 card or Neon record omitting unconsumed_inputs and episode.consumed
    with pending_inputs=1 fails closed to pending_input even under M9-A.

    Fails if may_send defaults absent work.unconsumed_inputs to 0 instead of pending_inputs, or if card_writer.neon_card
    defaults an absent record['unconsumed_inputs'] to 0 / consumed=True.
    """
    legacy_card = neon_card(
        turn={'state': 'idle'},
        episode={'state': 'open', 'input': MID, 'outcome': None},
        work={'running': 1, 'native_idle': False, 'pending_inputs': 1, 'wake': 'none', 'retry': False},
    )
    legacy_card['episode'].pop('consumed', None)
    legacy_card['work'].pop('unconsumed_inputs', None)
    assert sc.NEON_BG_PROMPT_SUPPORTED is True
    assert sc.may_send(legacy_card, only_if_idle=True) == {
        'ok': False, 'code': 'pending_input', 'resume': False}
    assert sc.may_send(legacy_card, only_if_idle=True, bg_prompt_supported=True) == {
        'ok': False, 'code': 'pending_input', 'resume': False}
    assert sc.may_send(legacy_card, only_if_idle=True, bg_prompt_supported=False) == {
        'ok': False, 'code': 'pending_input', 'resume': False}

    # Pre-H4 Neon record lacking unconsumed_inputs key completely: neon_card fails closed.
    legacy_rec = execution(
        last_input_uuid=MID, turned_generation=1, own_turn='idle', fully_idle=False, wake_pending=False,
        active_response='rpc-legacy', pending_inputs=[MID],
        tasks={'coverage': 'complete', 'items': [{'id': 't1', 'generation': 1, 'state': 'running'}]},
        schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0}, schedule_denied=[])
    legacy_rec.pop('unconsumed_inputs', None)
    built = card_writer.neon_card(legacy_rec, source={'prefix_ok': True, 'reconciled': True})
    assert built['work']['unconsumed_inputs'] == 1
    assert built['episode']['consumed'] is False
    assert sc.may_send(built, only_if_idle=True)['code'] == 'pending_input'
    assert sc.may_send(built, only_if_idle=True, bg_prompt_supported=True)['code'] == 'pending_input'


def test_k1_card_latch_shape_is_optional_validated_and_independent():
    latch = {'decider': sc.decider('dan', 'operator request', attested=True),
             'generation': 7, 'mode': 'forced', 'at': 1796610001.0}
    built = neon_card(operator_force_closed=latch)
    assert built['operator_force_closed'] == latch
    assert built['operator_force_closed'] is not latch
    assert built['operator_force_closed']['decider'] is not latch['decider']
    assert 'operator_force_closed' not in neon_card()
    defaulted = neon_card(operator_force_closed={'generation': None, 'at': float('nan')})
    assert defaulted['operator_force_closed'] == {'decider': None, 'generation': None, 'mode': 'forced', 'at': None}
    assert 'operator_force_closed' in sc.SEND_CODES and 'force_closed' not in sc.SEND_CODES
    for bad in ([], True, 'closed', {'generation': True}, {'generation': '7'}, {'generation': 7.0},
                {'mode': 'manual'}, {'decider': 'dan'}, {'decider': {'kind': 'unreviewed'}}):
        with pytest.raises(ValueError):
            neon_card(operator_force_closed=bad)


@pytest.mark.parametrize('kind', ['dan', 'manager'])
@pytest.mark.parametrize('owner', ['owned', 'gone'])
def test_k1_neon_latch_projection_roundtrip_and_explicit_reopen(kind, owner):
    latch = {'decider': sc.decider(kind, 'operator request', attested=True),
             'generation': 1, 'mode': 'forced', 'at': 1796610001.0}
    record = execution(
        execution_id=AGY, owner=owner, last_input_uuid=MID, turned_generation=1,
        account={'identity': 'fixture identity', 'label': 'neon:fixture'},
        process_witness=WITNESS, run_dir=PROVED['run_dir'], owner_evidence=copy.deepcopy(PROVED),
        operator_force_closed=copy.deepcopy(latch), close={'state': 'none'},
        unconsumed_inputs=[], generation_history=[])
    before = copy.deepcopy(record)
    built = card_writer.neon_card(record, source={}, delivery=delivery())
    assert built.get('operator_force_closed') == latch
    assert 'operator_force_closed' not in built['close'] and record == before
    unlatched = {k: v for k, v in record.items() if k != 'operator_force_closed'}
    plain = card_writer.neon_card(unlatched, source={}, delivery=delivery())
    assert set(built) == set(plain) | {'operator_force_closed'}
    assert 'operator_force_closed' not in plain
    assert 'operator_force_closed' not in card_writer.neon_card(
        {**unlatched, 'operator_force_closed': {}}, source={}, delivery=delivery())
    assert built['close'] == plain['close']
    assert (sc.phase(built), sc.settled(built), sc.may_close(built, mode='operator')) == (
        sc.phase(plain), sc.settled(plain), sc.may_close(plain, mode='operator'))
    body = {'id': AGY, 'card1': built}
    current = sc.from_neon_body(body, version=12, card_version=12, card_pending=False, store_identity='fixture')
    assert current['operator_force_closed'] == latch
    for pending, version in ((False, 11), (True, None)):
        behind = sc.from_neon_body(body, version=12, card_version=version,
                                   card_pending=pending, store_identity='fixture')
        assert sc.phase(behind) == 'unknown' and sc.may_send(behind)['code'] == 'unknown'
        assert 'operator_force_closed' not in behind
    assert sc.from_claude_row(_claude_row(built), store_identity='fixture')['operator_force_closed'] == latch
    assert sc.from_meta_row({'id': AGY, 'facts': {'card1': built}},
                            index_identity='fixture')['operator_force_closed'] == latch
    # The explicit host reopen archives the latch; history alone must not keep a new card force-closed.
    record['generation_history'].append({'generation': 1, 'operator_force_closed': record.pop('operator_force_closed')})
    reopened = card_writer.neon_card(record, source={}, delivery=delivery())
    assert 'operator_force_closed' not in reopened
    assert record['generation_history'][-1]['operator_force_closed'] == latch
    assert sc.may_send(reopened) == {'ok': True, 'code': None, 'resume': owner == 'gone'}


@pytest.mark.parametrize('only_if_idle', [True, False])
@pytest.mark.parametrize('process_state', ['alive', 'absent'])
def test_k1_may_send_refuses_force_closed_without_resume(only_if_idle, process_state):
    built = neon_card(process={'state': process_state})
    built['operator_force_closed'] = {'decider': sc.decider('dan'), 'generation': 1, 'mode': 'forced', 'at': 1.0}
    before = copy.deepcopy(built)
    assert sc.may_send(built, only_if_idle=only_if_idle) == {
        'ok': False, 'code': 'operator_force_closed', 'resume': False}
    assert built == before


def test_k1_pending_message_mirror_dedup_preserves_fail_closed():
    record = execution(
        last_input_uuid=MID, turned_generation=1, own_turn='idle', fully_idle=False, wake_pending=False,
        active_response='background RPC', pending_inputs=[MID], pending_message_uuids=[MID], unconsumed_inputs=[],
        tasks={'coverage': 'complete', 'items': [{'id': 'background task', 'generation': 1, 'state': 'running'}]})
    before = copy.deepcopy(record)
    built = card_writer.neon_card(record, source={})
    assert built['work']['pending_inputs'] == 1
    assert built['work']['unconsumed_inputs'] == 0 and built['episode']['consumed'] is True
    assert sc.may_send(built, bg_prompt_supported=True) == {'ok': True, 'code': None, 'resume': False}
    assert sc.may_send(built, bg_prompt_supported=False)['code'] == 'bg_rpc_open'
    cases = [{**record, 'unconsumed_inputs': [MID]},
             {**record, 'pending_message_uuids': [MID, 'unmirrored UUID']},
             {k: v for k, v in record.items() if k != 'unconsumed_inputs'}]
    for raw in cases:
        blocked = card_writer.neon_card(raw, source={})
        assert blocked['work']['unconsumed_inputs'] == 1 and blocked['episode']['consumed'] is False
        assert sc.may_send(blocked, bg_prompt_supported=True) == {
            'ok': False, 'code': 'pending_input', 'resume': False}
    assert record == before


def test_h19_lifecycle_end_reason_survives_diagnostic_deduplication():
    """WO-1/F1: the dedup loop must not shadow the lifecycle reason with a diagnostic object."""
    built = sc.card(id=CC, runtime='claude', lifetime_class='job', store={'kind': 'host_claude'},
                    process={'state': 'absent', 'absence_proved': True},
                    faults=[{'code': 'turn_interrupted_by_exit', 'detail': 'native process exited'}],
                    operator_force_closed={'generation': 1, 'mode': 'forced', 'at': 1.0})
    assert sc.lifecycle_state(built) == ('ended', 'force_closed')
    lifecycle = sc.assess(built)['lifecycle']
    assert lifecycle['end_reason'] == 'force_closed', lifecycle
    assert not isinstance(lifecycle['end_reason'], dict)


def test_h19_open_card_diagnostic_leaves_the_end_reason_null():
    """WO-1/F1: a live card carrying a diagnostic keeps end_reason None and still reports the diagnostic."""
    built = sc.card(id=CC, runtime='claude', lifetime_class='job', store={'kind': 'host_claude'},
                    process={'state': 'alive', 'ready': True}, turn={'state': 'idle'},
                    episode={'state': 'closed', 'outcome': 'succeeded'},
                    work={'coverage': 'complete', 'running': 0, 'wake': 'none', 'native_idle': True},
                    schedule={'coverage': 'complete'},
                    faults=[{'code': 'writer_stalled', 'detail': {'tick_age_ms': 9000}}])
    assessment = sc.assess(built)
    assert sc.lifecycle_state(built) == ('open', None)
    assert assessment['lifecycle']['end_reason'] is None, assessment['lifecycle']
    assert any(reason['code'] == 'writer_stalled' for reason in assessment['diagnostics']['codes'])
