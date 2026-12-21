"""The monthly Claude renewal handoff (claude_renewal.py): Unit 3's flow, one browser paste, no annual mode.

No native login or browser runs: the monthly flow is injected. Account status never consults this map, so
there is no status test here.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_renewal  # noqa: E402

KEY = 'fixture-flow-1'


def request(action, **extra):
    args = {'schemaVersion': 1, 'backend': 'claude', 'action': action, 'account': 'third',
            'mode': 'monthly', 'flowId': KEY}
    args.update(extra)
    return args


def flow_that(receipt_code='the-code'):
    """One injected monthly flow: hands out a link, then returns when its pasted code arrives."""
    seen = {}

    def monthly(label, request_code):
        seen['url'] = 'https://example.test/authorize?state=1'
        seen['pasted'] = request_code(seen['url'])
        seen['label'] = label
        return {'label': label, 'state': 'ready'}

    return monthly, seen


def test_start_answers_the_authorization_link_before_the_human_acts_and_paste_verifies_after():
    monthly, seen = flow_that()
    renewals = claude_renewal.LoginRenewals(monthly=monthly)
    started = renewals.request(request('start'))
    assert started == {'schemaVersion': 1, 'backend': 'claude-renewal', 'label': 'third', 'mode': 'monthly',
                       'flowId': KEY, 'phase': 'awaiting_code',
                       'authorization_url': 'https://example.test/authorize?state=1'}
    pasted = renewals.request(request('paste', code='the-code'))
    assert pasted['phase'] == 'verified'
    assert seen['pasted'] == 'the-code' and seen['label'] == 'third'


def test_annual_enrollment_is_refused_by_name():
    with pytest.raises(claude_renewal.ReaderError, match='annual enrollment is retired'):
        claude_renewal.LoginRenewals(monthly=flow_that()[0]).request(request('start', mode='annual'))


@pytest.mark.parametrize('change', [
    {'schemaVersion': 2}, {'backend': 'opencode'}, {'action': 'open'}, {'account': 'Third'},
    {'account': '../third'}, {'flowId': 'short'}, {'flowId': 'has space'}, {'extra': 1},
])
def test_an_invalid_request_is_refused_before_any_flow(change):
    body = request('start')
    body.update(change)
    with pytest.raises(claude_renewal.ReaderError) as caught:
        claude_renewal.LoginRenewals(monthly=flow_that()[0]).request(body)
    assert caught.value.code == 400


def test_a_flow_that_fails_before_showing_a_link_answers_its_own_error_by_name():
    def failing(label, request_code):
        raise ValueError(f'No native folder is bound to {label}; check claude_accounts status.')

    answer = claude_renewal.LoginRenewals(monthly=failing).request(request('start'))
    assert answer['phase'] == 'failed'
    assert answer['error'] == 'No native folder is bound to third; check claude_accounts status.'


def test_an_unexpected_native_error_is_named_without_its_private_words():
    def failing(label, request_code):
        raise RuntimeError('native dump: /home/daniel347x/.claude/secret')

    answer = claude_renewal.LoginRenewals(monthly=failing).request(request('start'))
    assert answer['phase'] == 'failed' and answer['error'] == 'RuntimeError'


def test_a_non_https_link_is_not_offered():
    def monthly(label, request_code):
        request_code('javascript:alert(1)')
        return {'label': label, 'state': 'ready'}

    answer = claude_renewal.LoginRenewals(monthly=monthly).request(request('start'))
    assert answer['phase'] == 'failed' and answer['error'] == 'the renewal did not offer an authorization link'


def test_paste_without_a_waiting_attempt_is_refused():
    with pytest.raises(claude_renewal.ReaderError) as caught:
        claude_renewal.LoginRenewals(monthly=flow_that()[0]).request(request('paste', code='the-code'))
    assert caught.value.code == 409


def test_a_second_attempt_with_the_same_flow_id_is_refused():
    renewals = claude_renewal.LoginRenewals(monthly=flow_that()[0])
    renewals.request(request('start'))
    with pytest.raises(claude_renewal.ReaderError, match='already open'):
        renewals.request(request('start'))
    renewals.request(request('close'))


def test_close_releases_the_native_handoff_and_answers_cancelled():
    renewals = claude_renewal.LoginRenewals(monthly=flow_that()[0])
    renewals.request(request('start'))
    assert renewals.request(request('close'))['phase'] == 'cancelled'
    assert renewals.request(request('close'))['phase'] == 'cancelled'  # an absent attempt is simply closed


def test_a_paste_whose_flow_fails_answers_failed_by_name_and_removes_the_attempt():
    def monthly(label, request_code):
        request_code('https://example.test/authorize')
        raise ValueError('the stored login is not the expected Max account for third')

    renewals = claude_renewal.LoginRenewals(monthly=monthly)
    renewals.request(request('start'))
    failed = renewals.request(request('paste', code='wrong'))
    assert failed['phase'] == 'failed' and failed['error'].startswith('the stored login is not the expected Max')
    with pytest.raises(claude_renewal.ReaderError, match='no longer waiting'):
        renewals.request(request('paste', code='wrong'))


def test_accounts_status_exposes_advance_renewal_warning_thresholds_for_ui(tmp_path):
    """WO-10: GET /api/claude/accounts carries both advance warning thresholds for static/claude-renewal.js."""
    import json
    import claude_accounts

    class StoreStub:
        def close(self):
            pass

    class RoomStub:
        def __init__(self):
            self.store = StoreStub()

        def login_watch_health(self):
            return {'ok': True, 'data': {'status': 'ready', 'accounts': [
                {'label': 'personal', 'status': 'ready', 'checked_at': '2027-01-15T07:00:00Z',
                 'login_expires_at': '2027-01-15T12:00:00Z', 'detail': None},
            ]}}

        def login_signins(self):
            return {'ok': True, 'data': {'signins': [
                {'label': 'personal', 'signed_in_at': '2027-01-01T00:00:00Z'},
            ]}}

        def running_sessions(self):  # §2.2 Room.running_sessions
            return {'ok': True, 'items': []}

    cfg = tmp_path / '.oc_config.json'
    cfg.write_text(json.dumps({
        'claude_login_warn_lead_s': 86400,
        'claude_signin_reminder_days': 7,
    }), encoding='utf-8')
    status = claude_accounts.AccountSwitch(
        core_status=lambda: {'selected': {'label': 'personal', 'epoch': 1}, 'accounts': [{'label': 'personal'}]},
        room=lambda: RoomStub(),
        config_path=cfg,
    ).status()
    assert status['claude_login_warn_lead_s'] == 86400
    assert status['claude_signin_reminder_days'] == 7

    missing_status = claude_accounts.AccountSwitch(
        core_status=lambda: {'selected': {'label': 'personal', 'epoch': 1}, 'accounts': [{'label': 'personal'}]},
        room=lambda: RoomStub(),
        config_path=tmp_path / 'absent.json',
    ).status()
    assert missing_status['claude_login_warn_lead_s'] is None
    assert missing_status['claude_signin_reminder_days'] is None
