"""Time seams, a real PTY with a stand-in CLI, and observational warning/guard coverage."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

from claude_headless import accounts, annual_enrollment, host, login_flow, login_warnings
import oc_claude_accounts
import oc_posture
import oc_usage


LAST = '2026-11-27T06:19:59.777Z'
END = datetime.fromisoformat(LAST).timestamp()
EARLY = END - 3 * 86400
WARN = EARLY - 3 * 86400
AUTH = {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
        'subscriptionType': 'max', 'loginExpiresAt': LAST}
URL = ('https://claude.com/cai/oauth/authorize?code=true&state=flow-state&'
       'redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback')


@pytest.mark.parametrize(('now', 'state', 'usable'), [
    (WARN - 1, 'ready', True), (WARN, 'expiring', True), (EARLY - 1, 'expiring', True),
    (EARLY, 'end_window', False), (END - 1, 'end_window', False), (END, 'expired', False),
])
def test_window_boundaries_are_early_and_progress_without_dismissing_the_warning(now, state, usable):
    row = accounts.login_health({'label': 'third'}, AUTH, now=now)
    assert row['state'] == state
    assert row['usable_for_new_work'] is usable
    assert datetime.fromisoformat(row['window_start_at']).timestamp() == EARLY
    assert datetime.fromisoformat(row['expires_at']).timestamp() == END
    assert (accounts.LOGIN_RUNBOOK in (row['warning'] or '')) is (state != 'ready')


def test_denied_login_uses_the_grant_end_not_the_access_token_and_unknown_does_not_refuse(tmp_path):
    account = {'label': 'third', 'config_dir': str(tmp_path)}
    path = accounts.credentials_path(account)
    path.write_text(json.dumps({'claudeAiOauth': {'accessToken': 'not public', 'expiresAt': 1000}}))
    unknown = accounts.login_health(account, {'loggedIn': True}, now=EARLY)
    assert unknown['usable_for_new_work'] is None and unknown['state'] == 'unknown'
    assert 'deadline unknown' in unknown['warning']
    path.write_text(json.dumps({'claudeAiOauth': {'loginEnded': 'time_limit', 'accessToken': '', 'refreshToken': '',
                                                'expiresAt': 0, 'refreshTokenExpiresAt': round(END * 1000)}}))
    denied = accounts.login_health(account, {}, now=EARLY)
    assert denied['state'] == 'signed_out' and denied['usable_for_new_work'] is False
    assert datetime.fromisoformat(denied['window_start_at']).timestamp() == EARLY
    assert 'not public' not in json.dumps(unknown) + json.dumps(denied)


def test_status_uses_each_native_folder_and_an_unreadable_one_does_not_mask_the_others(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/wrong-parent')
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'not public')
    emails = {k: f'{k}@example.invalid' for k in ('personal', 'work', 'third')}
    work, third = (str(tmp_path / f'.claude-{k}') for k in ('work', 'third'))
    registry = {'emails': emails, 'directories': [work, third]}
    (tmp_path / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': emails['personal']}}))
    seen = []

    def run(argv, env, **kw):
        assert argv[1:] == ['auth', 'status', '--json']
        assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env
        key = env.get('CLAUDE_CONFIG_DIR')
        seen.append(key)
        if key == work:
            raise subprocess.TimeoutExpired(argv, 30)
        auth = {**AUTH, 'token': 'not public',
                'email': emails['third' if key == third else 'personal']}
        return subprocess.CompletedProcess(argv, 0, json.dumps(auth), 'secret diagnostic')

    monkeypatch.setattr(accounts.subprocess, 'run', run)
    rows = accounts.login_rows(registry, now=WARN)
    assert seen == [None, work, third]
    assert {r['label']: r['login']['state'] for r in rows} == {
        'personal': 'expiring', 'work': 'unknown', 'third': 'expiring'}
    accounts._write(accounts.registry_path(), registry)
    assert accounts.resolve_account('third')['config_dir'] == third
    serialized = json.dumps(rows)
    assert 'not public' not in serialized and 'secret diagnostic' not in serialized


@pytest.mark.parametrize(('auth', 'now', 'refused'), [
    (AUTH, EARLY, True), ({**AUTH, 'loggedIn': False}, WARN - 1, True),
    (AUTH, WARN, False), (AUTH, EARLY - 1, False), ({**AUTH, 'loginExpiresAt': None}, EARLY, False),
])
def test_launch_preflight_refuses_only_known_auth_end(tmp_path, monkeypatch, auth, now, refused):
    class Process:
        returncode = 0

        def __init__(self, argv):
            self.argv = argv

        async def communicate(self):
            return (b'2.1.325' if '--version' in self.argv else json.dumps(auth).encode()), b'private diagnostic'

    async def spawn(*argv, **kw):
        return Process(argv)

    monkeypatch.setattr(host.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(accounts.time, 'time', lambda: now)
    selected = {'label': 'third', 'config_dir': str(tmp_path)}
    if refused:
        with pytest.raises(RuntimeError, match='Max-only launch refused: Claude third') as error:
            asyncio.run(host.subscription_preflight(selected))
        assert accounts.LOGIN_RUNBOOK in str(error.value)
    else:
        report = asyncio.run(host.subscription_preflight(selected))
        assert report['login']['state'] in ('unknown', 'expiring')
        assert report['login']['warning']


def test_blank_meter_cannot_hide_a_live_alternative_to_a_dead_default():
    dead = accounts.login_health({'label': 'work'}, AUTH, now=EARLY)
    other = accounts.login_health({'label': 'third'}, {**AUTH, 'loginExpiresAt': '2026-12-19T00:00:00Z'}, now=EARLY)
    unseen = accounts.login_health({'label': 'personal'}, {}, now=EARLY)
    proposal, = oc_posture.propose_logins([], {'claude': {'account': 'work'}},
                                         now=EARLY, aim=95, next_wake_h=1,
                                         claude_logins=[dead, other, unseen])
    assert proposal['proposal'] == 'switch' and proposal['to'] == 'third'
    assert proposal['selected_usable_for_new_work'] is False
    assert 'quota unknown' in proposal['why'] and accounts.LOGIN_RUNBOOK in proposal['why']


def test_a_dead_candidate_is_not_proposed_even_when_its_week_is_about_to_reset():
    logins = [{'family': 'claude', 'window': 'weekly', 'account': label, 'used': used, 'hours_left': hours,
               'burn_h6': 0, 'line': 1}
              for label, used, hours in [('personal', 74, 200), ('third', 85, 60), ('work', 20, 8)]]
    dead = accounts.login_health({'label': 'work'}, AUTH, now=EARLY)
    proposal, = oc_posture.propose_logins(logins, {'claude': {'account': 'personal'}}, now=EARLY, aim=95,
                                         next_wake_h=1, claude_logins=[dead])
    assert proposal['proposal'] == 'stay' and proposal['to'] is None


def test_first_warning_reaches_both_channels_once_and_renewal_clears_it(tmp_path):
    shown, sent = [], []
    source = dict(AUTH)

    def read(*, now):
        return [accounts.login_health({'label': 'third'}, source, now=now)]

    async def send(label, key):
        sent.append((label, key))
        return True

    def check(now):
        monitor = login_warnings.LoginWarnings(tmp_path, read=read, show=lambda *args: shown.append(args), notify=send)
        asyncio.run(monitor.observe(now))

    check(WARN - 1)
    assert not shown and not sent
    check(WARN)
    check(EARLY)  # entering the window and replacing the monitor do not repeat a delivered notice
    assert len(sent) == len(shown) == 1
    assert '2026-11-24T06:19:59' in shown[0][1] and accounts.LOGIN_RUNBOOK in shown[0][1]
    source['loginExpiresAt'] = '2026-12-19T13:44:01.955Z'
    check(EARLY + 1)
    assert read(now=EARLY + 1)[0]['warning'] is None
    assert len(sent) == len(shown) == 1
    check(datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp())
    assert len(sent) == len(shown) == 2


def annual_metadata(label, digit, deadline):
    return {'label': label, 'phase': 'stored', 'revision': digit * 32,
            'minted_at': accounts._iso(deadline - timedelta(days=365)), 'deadline': accounts._iso(deadline)}


def test_annual_delivery_is_per_source_and_only_newer_named_enrollment_clears(tmp_path, monkeypatch):
    shown, sent = [], []
    deadline = datetime.fromtimestamp(WARN, timezone.utc) + timedelta(days=14)
    first = annual_metadata('third', '1', deadline)
    source = {'third': first, 'work': annual_metadata('work', '2', deadline)}
    monthly = dict(AUTH)
    monkeypatch.setattr(accounts, 'observe_login', lambda *_: (None, None, None))
    monkeypatch.setattr(accounts, 'login_rows', lambda *, now: [
        {'label': label, 'login': accounts.login_health({'label': label}, auth, now=now)}
        for label, auth in [('third', monthly), ('work', {})]])
    monkeypatch.setattr(annual_enrollment, 'status', source.__getitem__)

    async def send(label, key):
        sent.append((label, key))
        return True

    def check(now):
        monitor = login_warnings.LoginWarnings(tmp_path, show=lambda *args: shown.append(args), notify=send)
        asyncio.run(monitor.observe(now))
        return accounts._read(monitor.path)

    check(WARN - 1)
    assert not shown and not sent
    markers = check(WARN)
    assert sorted(title for title, _ in shown) == ['Claude annual token needs renewal'] * 2 + ['Claude login needs renewal']
    assert all('estimated' in text and accounts._iso(deadline) in text and accounts.LOGIN_RUNBOOK in text
               for title, text in shown if 'annual' in title)
    monthly_key = accounts._iso(datetime.fromisoformat(LAST))
    assert set(sent) == {('third', monthly_key), ('third', 'annual:' + '1' * 32), ('work', 'annual:' + '2' * 32)}
    assert markers['third']['key'] == monthly_key
    active = markers['annual:third']
    assert check(WARN + 86400)['annual:third'] == active
    final_phase = WARN + 12 * 86400
    assert check(final_phase)['annual:third'] == active
    assert len(shown) == len(sent) == 3  # no repeat on a daily step or in the final 48 hours

    monthly['loginExpiresAt'] = '2026-12-19T13:44:01.955Z'
    source['work'] = annual_metadata('work', '3', deadline + timedelta(days=362))
    source['third'] = {'label': 'third', 'phase': 'unknown', 'revision': None, 'minted_at': None, 'deadline': None}
    markers = check(final_phase + 1)
    assert 'third' not in markers and markers['annual:work']['key'] is None
    assert markers['annual:third'] == active
    source['third'] = annual_metadata('third', '1', deadline + timedelta(days=362))
    assert check(final_phase + 2)['annual:third'] == active  # the same revision with contradictory dates
    source['third'] = first
    assert check(final_phase + 3)['annual:third'] == active  # popup was dismissed; no repeated delivery

    source['third'] = annual_metadata('third', '4', deadline + timedelta(days=362))
    renewed = check(final_phase + 4)['annual:third']
    assert renewed['key'] is None and renewed['revision'] == '4' * 32
    source['third'] = first
    assert check(final_phase + 5)['annual:third'] == renewed  # an older revision cannot rearm after renewal
    assert len(shown) == len(sent) == 3


def test_annual_notice_rechecks_its_own_revision_and_reuses_the_duty_route(monkeypatch):
    import oc_steer
    deadline = datetime.fromtimestamp(EARLY, timezone.utc)
    source = {'third': annual_metadata('third', '1', deadline), 'work': annual_metadata('work', '2', deadline)}
    monkeypatch.setattr(annual_enrollment, 'status', source.__getitem__)
    project = login_warnings.annual_warning
    monkeypatch.setattr(login_warnings, 'annual_warning', lambda label: project(label, now=EARLY))
    monkeypatch.setattr(accounts, 'login_statuses', lambda: pytest.fail('annual notice must not read monthly auth'))
    sent = []

    async def run_manager(args, text, target, *, who):
        assert args.queue and args.asks and not hasattr(args, 'live_recipient_only')
        sent.append((target, text, who['label']))
        return 0

    monkeypatch.setattr(oc_steer, 'run_manager', run_manager)
    key = 'annual:' + '1' * 32
    assert asyncio.run(oc_claude_accounts._expiry_notice('work', key)) == 1
    assert not sent
    assert asyncio.run(oc_claude_accounts._expiry_notice('third', key)) == 0
    (target, text, sender), = sent
    assert target == 'current' and sender == 'Claude login monitor'
    assert text.startswith('CLAUDE ANNUAL TOKEN WARNING')
    assert 'estimated annual token deadline' in text and 'has passed' in text and accounts._iso(deadline) in text
    assert 'Renew annual token for third' in text and '[ap:MKM0TW]' in text


def test_notice_routes_to_the_current_manager_on_duty_in_its_own_voice(monkeypatch):
    import oc_steer
    row = accounts.login_health({'label': 'third'}, AUTH, now=EARLY)
    monkeypatch.setattr(accounts, 'login_statuses', lambda: [row])
    seen = []

    async def run_manager(args, text, target, *, who):
        seen.append((args, text, target, who))
        return 0

    monkeypatch.setattr(oc_steer, 'run_manager', run_manager)
    assert asyncio.run(oc_claude_accounts._expiry_notice('third', 'superseded')) == 0
    assert not seen
    assert asyncio.run(oc_claude_accounts._expiry_notice('third', row['expires_at'])) == 0
    (args, text, target, sender), = seen
    assert target == 'current' and args.queue and args.asks and not args.rules
    assert sender['label'] == 'Claude login monitor'
    assert row['warning'] in text and '[ap:MKM0TW]' in text
    assert not hasattr(args, 'live_recipient_only')


def test_recovery_outcome_uses_the_existing_duty_route_without_reopening(monkeypatch):
    import oc_steer
    key = 'login-expiry:' + 'a' * 64
    text = 'CLAUDE LOGIN EXPIRY — sanitized fixture outcome'
    monkeypatch.setattr(login_warnings, 'recovery_notice_text',
                        lambda label, episode: text if (label, episode) == ('third', key) else None)
    monkeypatch.setattr(accounts, 'login_statuses', lambda: pytest.fail('do not re-read current credentials for an outcome'))
    sent = []

    async def run_manager(args, message, target, *, who):
        assert args.live_recipient_only and args.queue and args.asks and not args.rules
        sent.append((target, message, who['label']))
        return 0

    monkeypatch.setattr(oc_steer, 'run_manager', run_manager)
    assert asyncio.run(oc_claude_accounts._expiry_notice('work', key)) == 1
    assert asyncio.run(oc_claude_accounts._expiry_notice('third', key)) == 0
    assert sent == [('current', text, 'Claude login monitor')]


@pytest.mark.parametrize('link', [
    URL,
    'https://claude.ai/oauth/authorize?native_opaque_authorization_id',
    'https://claude.ai/oauth/authorize?native_opaque_authorization_id&login_hint=personal%40example.invalid',
])
def test_manual_paste_round_trip_is_private_in_a_real_pty(link, capsys, tmp_path):
    fixture = tmp_path / 'native.py'
    fixture.write_text(
        'import select, sys, termios, time\n'
        'assert sys.stdin.isatty() and sys.stdout.isatty()\n'
        'assert not termios.tcgetattr(sys.stdin.fileno())[3] & termios.ECHO\n'
        'print("private output must not escape", flush=True)\n'
        f'url = {link!r}\n'
        'print("\\x1b]8;;" + url[:25], end="", flush=True)\n'
        'time.sleep(.05)\n'
        'print(url[25:] + "\\x1b\\\\Open this link\\x1b]8;;\\x1b\\\\", flush=True)\n'
        'assert select.select([sys.stdin], [], [], 2)[0], "The wrapper did not recognize the link"\n'
        'assert sys.stdin.readline().strip() == "synthetic#paste"\n'
        'print("private output after paste must not escape", flush=True)\n'
    )
    seen = []
    login_flow.run_login_flow([sys.executable, str(fixture)], {}, lambda url: seen.append(url) or 'synthetic#paste')
    assert seen == [link]
    assert not any(capsys.readouterr())


@pytest.mark.parametrize('label', ['personal', 'third'])
def test_renewal_targets_a_signed_out_folder_and_verifies_the_email_without_reselecting(label, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    path = None if label == 'personal' else str(tmp_path / '.claude-third')
    expected = label + '@example.invalid'
    row = {'label': label, 'config_dir': path, 'email': expected, 'auth': {'loggedIn': False}}
    monkeypatch.setattr(accounts, 'login_rows', lambda: [row])
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_REFRESH_TOKEN', 'not public')
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'not public')
    selector = tmp_path / 'selector.json'
    selector.write_text('untouched')
    monkeypatch.setattr(accounts, 'selector_path', lambda: selector)
    seen = []

    def flow(argv, env, callback):
        assert not any(key in env for key in ('CLAUDE_CODE_OAUTH_REFRESH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN'))
        assert env.get('CLAUDE_CONFIG_DIR') == path
        if path is None:
            assert 'CLAUDE_CONFIG_DIR' not in env
        seen.append(argv[1:])

    monkeypatch.setattr(login_flow, 'run_login_flow', flow)
    monkeypatch.setattr(accounts, 'auth_status', lambda directory: {**AUTH, 'email': 'wrong@example.invalid'})
    with pytest.raises(ValueError, match='not the expected Max account'):
        login_flow.renew_login(label, None)
    monkeypatch.setattr(accounts, 'auth_status', lambda directory: {**AUTH, 'email': expected})
    assert login_flow.renew_login(label, None)['logged_in'] is True
    assert seen == [['auth', 'login', '--claudeai', '--email', expected]] * 2
    assert selector.read_text() == 'untouched'


def test_usage_preserves_quota_when_the_sign_in_window_is_open():
    login = accounts.login_health({'label': 'third'}, AUTH, now=EARLY)
    raw = {'ok': True, 'plan': 'max', 'account': {'label': 'third'},
           'windows': [{'label': '5h', 'percent': 8, 'resets_at': END},
                       {'label': 'weekly', 'percent': 24, 'resets_at': END}], 'login': login}
    text = '\n'.join(oc_usage.render(raw, None))
    assert '8%' in text and '24%' in text and login['warning'] in text
