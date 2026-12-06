"""Annual enrollment through the real PTY and private store, with a stand-in for Claude Code."""
from datetime import datetime, timedelta, timezone
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import stat
import sqlite3
import sys
import textwrap
from types import SimpleNamespace

import pytest

from claude_headless import accounts, annual_enrollment as annual, launch, login_flow
from claude_headless import login_warnings
import oc_claude_accounts as cli


LINK = ('https://claude.com/cai/oauth/authorize?code=true&'
        'redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback'
        '&state=test-flow&code_challenge=test-challenge')
MINT = datetime(2027, 6, 1, 17, 32, 11, tzinfo=timezone.utc)  # 365 days crosses a leap day.
RECORD = '.local/state/opencode-companion/claude-annual-enrollments/third.json'


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / 'operator'
    monkeypatch.setenv('HOME', str(root))
    accounts._write(accounts.registry_path(), {'emails': {'third': 'test@example.invalid'}})
    (root / '.claude-third').mkdir()
    (root / '.claude-third' / '.credentials.json').write_text('native login left alone')
    accounts.selector_path().parent.mkdir(parents=True)
    accounts.selector_path().write_text('selector left alone')
    monkeypatch.setattr(annual, '_utc_now', lambda: MINT)
    monkeypatch.setattr(accounts, 'auth_status', lambda *_: pytest.fail('annual capture must not use live auth'))
    return root


@pytest.fixture
def provider(tmp_path, monkeypatch):
    def install(mode='success', *, layout='ink'):
        program = tmp_path / 'native-setup'
        program.write_text(f'#!{sys.executable}\nmode = {mode!r}\nlayout = {layout!r}\nlink = {LINK!r}\n'
                           + textwrap.dedent(r'''
            import hashlib
            import os
            from pathlib import Path
            import sys
            import termios
            import time
            import tty

            assert sys.argv[1:] == ['--debug-to-stderr', 'setup-token']
            assert sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()
            assert not termios.tcgetattr(0)[3] & (termios.ECHO | termios.ECHONL)
            assert termios.tcgetwinsize(1)[1] > 80
            assert Path.cwd() == Path.home()
            assert os.environ['CLAUDE_CONFIG_DIR'] == str(Path.home() / '.claude')
            assert os.environ['TMPDIR'] == str(Path.home())
            for name in ('BROWSER', 'DISPLAY', 'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY',
                         'CLAUDE_CODE_OAUTH_REFRESH_TOKEN', 'CLAUDE_PTY_RECORD', 'XDG_CONFIG_HOME'):
                assert name not in os.environ
            # Leave a non-secret witness for asserting exact scratch and child cleanup.
            Path(__file__).with_suffix('.home').write_text(str(Path.home()))
            if mode == 'no_link':
                print('Finished without a manual flow.')
                sys.exit(0)
            if mode == 'foreign_link':
                print(link.replace('claude.com/', 'not-the-provider.invalid/', 1))
                print('Paste code here if prompted >')
                sys.exit(0)
            def success(value, footer=True):
                if layout != 'plain':
                    # Claude Code 2.1.325 draws these rows without literal newlines.
                    field = value.encode('ascii')
                    if mode == 'token_gap':
                        field = field[:30] + b'\x1b[C' + field[30:]
                    data = (
                        b'\r\x1b[1C\x1b[1B\x1b[38;5;114m\xe2\x9c\x93 '
                        b'Long-lived authentication token created successfully!\r\x1b[1B\x1b[39m\x1b[K'
                        b'\r\x1b[1C\x1b[1BYour\x1b[7GOAuth\x1b[13Gtoken\x1b[19G(valid'
                        b'\x1b[26Gfor\x1b[30G1\x1b[32Gyear):\r\x1b[1C\x1b[1B\x1b[K'
                        b'\r\x1b[1C\x1b[1B\x1b[38;5;220m' + field
                    )
                    if footer:
                        move = {
                            'ink': b'\r\x1b[1C\x1b[2B',
                            'adjacent': b'\r\x1b[1C\x1b[1B',
                            'same_row': b'\r',
                        }[layout]
                        data += move + b"\x1b[38;5;246mStore this token securely. You won't be able to see it again."
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                    return
                print('\x1b[32m✓ Long-lived authentication token created successfully!\x1b[0m\r\n\r\n'
                      ' Your\xa0OAuth token (valid for 1 year):\r\n\r\n', end='', flush=True)
                print(' \x1b[33m' + value[:30], end='', flush=True)
                time.sleep(0.025)
                print(value[30:] + '\x1b[0m\r\n', flush=True)
                if footer:
                    print(' Store this token securely. You won’t be able to see it again.', flush=True)

            tty.setraw(0)
            if layout != 'plain':
                print('Welcome\x1b[9Gto\x1b[12GClaude', flush=True)
            if mode == 'premature_frame':
                success('sk-ant-oat01-' + os.urandom(32).hex())
            # The first read can end exactly after the redirect_uri, before OAuth state.
            lead, tail = link.split('&state=')
            print('\x1b]8;;' + lead, end='', flush=True)
            time.sleep(0.025)
            print('&state=' + tail + '\x1b\\Open this link\x1b]8;;\x1b\\', flush=True)
            print('Paste code here if prompted > ', end='', flush=True)
            data = b''
            while not data.endswith(b'\r'):
                chunk = os.read(0, 4096)
                if not chunk:
                    sys.exit(3)
                data += chunk
            assert data.startswith(b'\x1b[200~') and data.endswith(b'\x1b[201~\r')
            code = data[6:-7]
            assert code
            if mode == 'premature_frame':
                sys.exit(0)
            token = 'sk-ant-oat01-' + hashlib.sha256(code).hexdigest()
            # Exercise telemetry-looking noise, token-like bytes and even an echo in the PTY.
            print('\r\nprivate transcript: ' + code.decode() + '\r\nexport CLAUDE_CODE_OAUTH_TOKEN=' + token,
                  file=sys.stderr, flush=True)

            if mode == 'rejected':
                print('\x1b[31mNative exchange failed.\x1b[0m\r\n'
                      'Press Enter to retry, or any other key to cancel.', flush=True)
            cursor_failures = {
                'ink_retry': 'Press\x1b[7GEnter\x1b[13Gto\x1b[16Gretry, or any other key to cancel.',
                'ink_close': 'Press\x1b[7Gany\x1b[11Gkey\x1b[15Gto\x1b[18Gclose.',
            }
            if mode in cursor_failures:
                print('\r\x1b[1E\x1b[31m' + cursor_failures[mode] + '\x1b[0m', end='', flush=True)
            if mode == 'rejected' or mode in cursor_failures:
                # A native retry view stays open; a delayed faux success must not be credited.
                time.sleep(0.15)
            if mode == 'notice_only':
                sys.exit(0)
            if mode == 'incomplete':
                success(token, footer=False)
                sys.exit(0)
            success(token)
            success(token + 'other' if mode == 'ambiguous' else token)
            sys.exit(9 if mode == 'nonzero' else 0)
        '''))
        program.chmod(0o700)
        monkeypatch.setattr(launch, 'CLI', str(program))
        return program.with_suffix('.home')
    return install


def private_code():
    return secrets.token_urlsafe(24) + '#' + secrets.token_urlsafe(24)


def fixture_token(code):
    return 'sk-ant-oat01-' + hashlib.sha256(code.encode()).hexdigest()


def assert_private(surface, code):
    if code in surface or fixture_token(code) in surface or 'private transcript' in surface:
        pytest.fail('The private paste or transcript left the native flow.', pytrace=False)


def test_private_launch_capture_is_owner_only_and_keeps_the_exact_revision(home, monkeypatch):
    marker = 'fixture-' + secrets.token_hex(16)
    first = annual._store('third', marker)['revision']
    path = home / RECORD
    monkeypatch.setattr(annual, '_utc_now', lambda: MINT + timedelta(days=366))
    capture = annual.capture_launch_credential('third', first)
    assert capture.revision == first
    if capture.token != marker or marker in repr(capture):
        pytest.fail('Private annual capture was not kept in memory only.', pytrace=False)
    second = annual._store('third', 'different fixture value')['revision']
    assert capture.revision != second and annual.capture_launch_credential('third').revision == second
    with pytest.raises(annual.AnnualCredentialUnavailable):
        annual.capture_launch_credential('third', first)
    path.chmod(0o640)
    with pytest.raises(annual.AnnualCredentialUnavailable):
        annual.capture_launch_credential('third')
    path.chmod(0o600)
    other = path.with_suffix('.replaced')
    path.rename(other)
    path.symlink_to(other)
    with pytest.raises(annual.AnnualCredentialUnavailable):
        annual.capture_launch_credential('third')


@pytest.mark.parametrize('legacy', [False, True])
def test_recorded_auth_failure_retires_only_that_revision_for_capture_and_status(home, legacy):
    first = annual._store('third', 'inert annual credential')['revision']
    binding = {'mode': accounts.ANNUAL_OAUTH, 'label': 'third', 'revision': first,
               'config_dir': '/old native folder', 'identity': None}
    path = accounts.selector_path().parent / 'claude-headless/host.sqlite3'
    path.parent.mkdir()
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)')
        db.execute('CREATE TABLE recoveries(sid TEXT, rid TEXT, body TEXT)')
        key = ('login-expiry:' + hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
               if legacy else accounts.login_expiry_key(binding))
        db.execute('INSERT INTO meta VALUES (?, ?)', (key, accounts.ANNUAL_AUTH_FAILED))
        db.execute('INSERT INTO recoveries VALUES (?, ?, ?)',
                   ('old session', 'login-expiry:1', json.dumps({'expiry': {'binding': binding}})))
    reading = annual.status('third')
    assert reading['phase'] == 'revoked' and reading['revision'] == first
    assert 'monthly sign-in' in reading['warning'] and 'setup-token third' in reading['warning']
    for revision in (None, first):
        with pytest.raises(annual.AnnualCredentialUnavailable) as error:
            annual.capture_launch_credential('third', revision)
        assert error.value.revoked
    replacement = annual._store('third', 'replacement inert credential')['revision']
    assert replacement != first
    assert annual.status('third')['phase'] == 'stored'
    assert annual.capture_launch_credential('third').revision == replacement


@pytest.mark.parametrize('layout', ['plain', 'ink', 'adjacent'])
def test_store_exact_capture_and_read_expiry_without_consulting_native_accounts(
        layout, home, provider, monkeypatch, capsys):
    witness = provider(layout=layout)
    if layout != 'plain':
        # Split every CSI, the UTF-8 check mark and the token across real PTY reads.
        monkeypatch.setattr(login_flow, 'os', SimpleNamespace(
            read=lambda fd, _: os.read(fd, 1), close=os.close, write=os.write))
    for key in ('BROWSER', 'DISPLAY', 'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY',
                'CLAUDE_CODE_OAUTH_REFRESH_TOKEN', 'CLAUDE_PTY_RECORD', 'XDG_CONFIG_HOME'):
        monkeypatch.setenv(key, 'inherited value')
    now = [MINT]
    monkeypatch.setattr(annual, '_utc_now', lambda: now[0])
    code = private_code()

    with annual.start('third') as flow:
        assert flow.result() == {'label': 'third', 'phase': 'awaiting_code',
                                 'deadline': None, 'revision': None, 'authorization_url': LINK}
        scratch = Path(witness.read_text())
        assert scratch.is_dir()
        assert annual.status('third')['phase'] == 'not_enrolled'
        real_write = accounts._write

        def during_commit(path, record):
            assert flow.result() == {'label': 'third', 'phase': 'completing', 'deadline': None, 'revision': None}
            real_write(path, record)

        monkeypatch.setattr(accounts, '_write', during_commit)
        result = flow.paste(code + '\n')
    assert not scratch.exists()
    assert_private(json.dumps(result), code)
    assert result['phase'] == 'stored'
    record_path = home / RECORD
    record = json.loads(record_path.read_bytes())
    if not secrets.compare_digest(record['token'], fixture_token(code)):
        pytest.fail('The stored token is not the complete provider field.', pytrace=False)
    assert record['schema'] == 'claude-annual-enrollment/1'
    assert stat.S_IMODE(record_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(record_path.parent.stat().st_mode) == 0o700
    assert record_path.stat().st_uid == os.getuid()
    assert set(result) == {'label', 'phase', 'deadline', 'revision'}
    deadline = MINT + timedelta(days=365)
    assert result['deadline'] == '2028-05-31T17:32:11Z'
    assert result['revision'] == record['revision']
    assert annual.status('third') == {**result, 'minted_at': '2027-06-01T17:32:11Z'}
    now[0] = deadline
    phase = annual.status('third')
    assert phase == {**result, 'phase': 'expired', 'minted_at': '2027-06-01T17:32:11Z'}
    assert annual.status('work')['phase'] == 'not_enrolled'
    assert not any(capsys.readouterr())
    assert (home / '.claude-third' / '.credentials.json').read_text() == 'native login left alone'
    assert accounts.selector_path().read_text() == 'selector left alone'


def test_cursor_positioned_welcome_is_not_a_setup_result():
    screen = login_flow._setup_screen(b'\x1b[1mWelcome\x1b[9Gto\x1b[12GClaude\x1b[0m')
    assert screen == b'Welcome to Claude'
    assert login_flow._SETUP_TOKEN.search(screen) is None
    assert not any(marker in screen for marker in login_flow._SETUP_FAILURE)


@pytest.mark.parametrize('mode,layout', [
    ('no_link', 'plain'), ('foreign_link', 'plain'), ('premature_frame', 'ink'),
    ('rejected', 'plain'), ('notice_only', 'ink'), ('incomplete', 'ink'),
    ('nonzero', 'ink'), ('ambiguous', 'ink'), ('token_gap', 'ink'), ('success', 'same_row'),
    ('ink_retry', 'plain'), ('ink_close', 'plain'),
])
def test_wrong_or_incomplete_native_flow_never_stores(mode, layout, home, provider, capsys):
    witness = provider(mode, layout=layout)
    code = private_code()
    with annual.start('third') as flow:
        view = flow.result()
        if mode not in ('no_link', 'foreign_link'):
            assert view.get('authorization_url') == LINK
            view = flow.paste(code)
        assert view == {'label': 'third', 'phase': 'failed', 'deadline': None, 'revision': None}
    assert not (home / RECORD).exists()
    assert not Path(witness.read_text()).exists()
    assert not any(capsys.readouterr())


@pytest.mark.parametrize('code', [None, '', ' \n '])
def test_empty_paste_and_a_second_submission_do_not_store(code, home, provider):
    witness = provider()
    with annual.start('third') as flow:
        assert flow.paste(code)['phase'] == 'failed'
        assert flow.paste(private_code())['phase'] == 'failed'
    assert not (home / RECORD).exists()
    assert not Path(witness.read_text()).exists()


def test_abandon_and_unknown_label_do_not_change_store(home, provider):
    witness = provider()
    with pytest.raises(ValueError, match='No registered Claude account'):
        annual.start('work')
    with pytest.raises(ValueError, match='lowercase letters'):
        annual.start('../third')
    assert not witness.exists()
    with annual.start('third') as flow:
        assert flow.result()['phase'] == 'awaiting_code'
    assert flow.result() == {'label': 'third', 'phase': 'cancelled', 'deadline': None, 'revision': None}
    assert not Path(witness.read_text()).exists()
    assert not (home / RECORD).exists()


def test_replacement_is_atomic_and_a_failed_replace_keeps_old_token(home, provider, monkeypatch, capsys):
    provider()
    first, second = private_code(), private_code()
    with annual.start('third') as flow:
        assert flow.paste(first)['phase'] == 'stored'
    path = home / RECORD
    before = path.read_bytes()
    original = annual.status('third')
    monkeypatch.setattr(annual, '_utc_now', lambda: MINT + timedelta(minutes=4))
    with monkeypatch.context() as failed_write:
        def fail_replace(source, destination):
            assert destination == path
            assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
            raise OSError('private transcript: ' + second)

        failed_write.setattr(os, 'replace', fail_replace)
        with annual.start('third') as flow:
            assert flow.paste(second)['phase'] == 'failed'
    if before != path.read_bytes():
        pytest.fail('The prior token was modified before replacement.', pytrace=False)
    assert annual.status('third') == original
    with annual.start('third') as flow:
        assert flow.paste(second)['phase'] == 'stored'
    updated = annual.status('third')
    assert updated['revision'] != original['revision']
    assert updated['deadline'] == '2028-05-31T17:36:11Z'
    assert list(path.parent.iterdir()) == [path]
    got = json.loads(path.read_bytes())['token']
    if not secrets.compare_digest(got, fixture_token(second)):
        pytest.fail('The replacement did not store the second provider field.', pytrace=False)
    assert not any(capsys.readouterr())


def test_named_cli_paste_and_status_never_print_bearer_or_code(home, provider, monkeypatch, capsys):
    provider()
    code = private_code()
    monkeypatch.setattr(sys, 'stdin', StringIO(code + '\n'))
    assert cli.main(['setup-token', 'third']) == 0
    output = capsys.readouterr()
    assert_private(output.out + output.err, code)
    assert output.out.count('https://') == 1
    assert 'Paste the code#state here' in output.err
    monkeypatch.setattr(cli.accounts, 'status', lambda: {'active': {}, 'accounts': [{'label': 'third'}]})
    monkeypatch.setattr(cli, 'connect', lambda **_: (_ for _ in ()).throw(cli.SeatError('no test host')))
    assert cli.main(['status', '--json']) == 0
    output = capsys.readouterr()
    assert_private(output.out + output.err, code)
    reading = json.loads(output.out)['accounts'][0]['annual_enrollment']
    assert reading == annual.status('third')
    assert reading['phase'] == 'stored'
    assert 'authorization_url' not in reading


def test_corrupt_record_has_unknown_metadata_and_is_not_read_as_a_token(home):
    path = home / RECORD
    path.parent.mkdir(parents=True)
    for content in ('false', '{"token":', json.dumps({'token': fixture_token(private_code())})):
        path.write_text(content)
        assert annual.status('third') == {'label': 'third', 'phase': 'unknown',
                                          'deadline': None, 'revision': None, 'minted_at': None}
        reading = login_warnings.annual_warning('third', now=MINT.timestamp())
        assert reading['state'] == 'unknown' and reading['warning'] is None


def test_annual_warning_uses_the_existing_store_estimate_and_fourteen_day_lead(home):
    stored = annual._store('third', fixture_token(private_code()))
    deadline = datetime.fromisoformat(stored['deadline'])
    edge = deadline - timedelta(days=14)
    for clock, expected in ((edge - timedelta(seconds=1), 'ready'), (edge, 'expiring'),
                            (deadline, 'past_estimate'), (deadline + timedelta(days=1), 'past_estimate')):
        reading = login_warnings.annual_warning('third', now=clock.timestamp())
        assert reading['state'] == expected
        assert reading['deadline'] == stored['deadline'] and reading['revision'] == stored['revision']
        if clock < edge:
            assert reading['warning'] is None
        else:
            assert 'estimated deadline' in reading['warning'] or 'estimated annual token deadline' in reading['warning']
            assert stored['deadline'] in reading['warning'] and 'Renew annual token for third' in reading['warning']
            assert accounts.LOGIN_RUNBOOK in reading['warning']
    absent = login_warnings.annual_warning('work', now=deadline.timestamp())
    assert absent['state'] == 'not_enrolled' and absent['warning'] is None
