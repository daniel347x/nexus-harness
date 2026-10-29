"""Large local receipts must never become large Manager inputs; no live host/inference."""
from types import SimpleNamespace

import pytest

from claude_headless.manager_notice import MAX_NOTICE_BYTES, bounded_notice, notice_value
from claude_headless.observer_recovery import ObserverRecovery
from claude_headless.quota_wake import QuotaWake


OP = '1fa5a0e7-13f2-4196-8f8e-4f2f64c2f4b3'
MARKER = 'PER_SESSION_RECEIPT_MUST_NOT_BE_INLINED'


def bloated_record():
    # Mirrors service.evidence.rows_backfill plus the repeated facts/phases/start receipts.
    sessions = {f'cc-session-{i}': {'built_through': i, 'reason': MARKER} for i in range(3000)}
    bulk = {'rows_backfill': {'built_through': sessions},
            'phases': {'historical_records': sessions, 'inspected': {'sessions': sessions}}}
    return {'operation_id': OP, 'facts': bulk,
        'pages': {'master': {'ap_id': '[ap:MASTER123]', 'publication': 'pending'}, **{
            f'program-{i}': {'ap_id': f'[ap:PROGRAM{i}]', 'publication': 'pending'} for i in range(3000)}},
        'routes': {f'program-{i}': {'status': 'pending', 'problem': bulk} for i in range(3000)},
        'observations': [{'observation_id': str(i), 'status': 'stop_uncertain',
                          'terminal_evidence': bulk, 'retirement': bulk} for i in range(3000)],
        'transition': {'request': {'kind': 'account_switch', 'account': 'third'},
            'direction': 'continue_destination', 'phase': 'service_ready', 'requested_transition': 'succeeded',
            'old_host_exit_observed': True,
            'service': {'state': 'ready', 'account': {'label': 'third', 'epoch': 4}, 'evidence': bulk},
            'manager': {'state': 'ready', 'policy': 'current', 'receipt': bulk},
            'effects': {str(i): {'kind': 'close_native', 'events': [bulk]} for i in range(3000)},
            'errors': []}}


def compose(record):
    return ObserverRecovery(SimpleNamespace(get=lambda *args: record)).notice_text(OP)


@pytest.mark.parametrize('outcome', ['complete', 'restored', 'recovery_required', 'restart', 'manager_failed', 'legacy'])
def test_large_lifecycle_and_observer_index_keep_outcomes_commands_not_bulk(outcome):
    record = bloated_record()
    transition = record['transition']
    if outcome in ('restored', 'recovery_required'):
        transition.update(requested_transition='failed', direction='restore_old')
        transition['service']['account'] = {'label': 'personal', 'epoch': 3}
        transition['errors'] = [{'phase': 'applying_target', 'type': 'OSError',
                                 'message': 'destination auth failed', 'evidence': record['facts']}] * 3000
    if outcome == 'recovery_required':
        transition.update(phase='recovery_required')
        transition['service']['state'] = 'failed'
        transition['manager']['state'] = 'pending'
    if outcome == 'restart':
        transition['request']['kind'] = 'restart'
    if outcome == 'manager_failed':
        transition['manager'].update(state='failed', error='Manager transport ended')
    if outcome == 'legacy':
        del record['transition']
        record['facts'].update(outcome='cancelled', failure='observer stop failed')
    retained_facts = record['facts']
    retained_rows = record['observations']
    text = compose(record)
    assert len(text.encode('utf-8')) <= MAX_NOTICE_BYTES == 4096
    assert MARKER not in text and 'cc-session-' not in text and 'Operation facts:' not in text
    assert 'Observers: 3000' in text and 'Programs: 3000' in text
    assert '[ap:MASTER123]' in text and f'bash scripts/claude_restart.sh --status {OP}' in text
    if outcome == 'legacy':
        assert text.startswith('AUTOMATED OBSERVER RECOVERY INDEX')
        assert 'cancelled' in text and 'observer stop failed' in text
    else:
        assert f'bash scripts/claude_restart.sh --recover {OP}' in text
        assert 'Action receipts: 3000; close_native: 3000' in text
        assert 'Requested: ' in text and 'Actual observed account:' in text and 'Manager transport:' in text
        if outcome == 'restored':
            assert 'ACCOUNT SWITCH FAILED — SERVICE RESTORED' in text
            assert 'personal (epoch 3)' in text and 'Service: ready' in text
        elif outcome == 'recovery_required':
            assert 'ACCOUNT SWITCH FAILED — SERVICE RESTORED' not in text
            assert 'recovery_required' in text and 'Service: failed' in text
            assert 'Remaining obstacle: destination auth failed' in text
        elif outcome == 'manager_failed':
            assert 'Manager transport: failed' in text and 'Remaining obstacle: Manager transport ended' in text
        elif outcome == 'restart':
            assert text.startswith('AUTOMATED RESTART RECOVERY')
        else:
            assert 'ACCOUNT SWITCH COMPLETE' in text and 'third (epoch 4)' in text and 'Service: ready' in text
    # The compact projection must not trim the retained evidence itself.
    assert record['facts'] is retained_facts and record['observations'] is retained_rows
    assert len(record['facts']['rows_backfill']['built_through']) == 3000
    assert len(record['observations']) == 3000 and len(record['routes']) == 3000
    if outcome != 'legacy':
        assert len(transition['effects']) == 3000


def test_long_multibyte_errors_keep_critical_outcome_index_and_footer():
    record = bloated_record()
    transition = record['transition']
    transition.update(phase='recovery_required', requested_transition='failed')
    transition['errors'] = [{'phase': 'starting', 'type': 'RuntimeError', 'message': 'Cannot start ' + '💥' * 10000},
                            {'phase': 'recovering', 'type': 'OSError', 'message': 'Still blocked ' + '🌍' * 10000}]
    text = compose(record)
    for value in ('ACCOUNT SWITCH FAILED', 'recovery_required', 'Cannot start', 'Still blocked',
                  'Remaining obstacle:', '[ap:MASTER123]', '--status ' + OP, '--recover ' + OP):
        assert value in text
    assert len(text.encode()) <= MAX_NOTICE_BYTES and '�' not in text


@pytest.mark.parametrize('kind', ['five_hour', 'account_switch'])
def test_large_quota_and_legacy_switch_episodes_use_counts_and_local_pointer(kind):
    wake = QuotaWake(SimpleNamespace(store=None), clock=lambda: 1800000300)
    episode = {'episode_id': 'episode-1', 'kind': kind, 'detected_at': 1799999900,
        'resets_at': 1800000000, 'due_at': 1800000300, 'outcome': 'failed', 'requested_account': 'third',
        'account': {'label': 'personal', 'epoch': 4}, 'switch_failure': 'Auth failed ' + '🌍' * 10000,
        'quota': {'ok': True, 'windows': [{'label': 'weekly', 'percent': 99}] * 3000},
        'affected': [{'execution_id': MARKER, 'program': MARKER, 'source': 'quota_halt'}] * 3000,
        'closed': [MARKER] * 3000, 'stopped': [MARKER] * 3000,
        'host_exit_observed': {'receipt': MARKER}}
    text = wake.message(episode)
    assert len(text.encode()) <= MAX_NOTICE_BYTES and MARKER not in text
    assert 'Episode: episode-1' in text and 'bash scripts/oc.sh claude_notices list --json' in text
    if kind == 'five_hour':
        assert 'Affected: 3000 entries; quota halts: 3000' in text
        assert '[ap:T1TNT3]' in text and '[ap:TEUN9Y]' in text
    else:
        assert 'AUTOMATED ACCOUNT SWITCH FAILED' in text and 'Auth failed' in text
        assert 'Closed idle Claude sessions: 3000' in text and "process-tree proof: 3000" in text
        assert '2997 more windows' in text and '[ap:4Y02WI]' in text


def test_utf8_ceiling_reserves_pointers_and_never_stringifies_nested_values():
    footer = 'Read-only: --status ' + OP + '\nRecovery: --recover ' + OP
    text = bounded_notice('🌍' * 10000, footer=footer)
    assert len(text.encode()) <= MAX_NOTICE_BYTES and text.endswith(footer) and '�' not in text
    assert len(bounded_notice('🌍' * 10000, footer='🌍' * 10000).encode()) <= MAX_NOTICE_BYTES
    assert notice_value({'sessions': [MARKER] * 3000}) == 'details retained locally'


def test_already_admitted_notice_bytes_are_not_rewritten_or_sent_again():
    retained = 'old exact bytes ' + '🌍' * 10000
    wake = QuotaWake(SimpleNamespace(store=None), clock=lambda: 0)
    assert wake.message({'submission': {'submitted': retained}}) == retained
