"""Offline native account storage/transition contract; never a real login/restart."""
import asyncio
import json
from pathlib import Path
import pytest
from claude_headless import accounts, restart
from test_claude_headless_restart import Harness, rec


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    return tmp_path


def native(home, directory=None, email='personal@example.test'):
    root = Path(directory) if directory else home / '.claude'
    root.mkdir(parents=True, exist_ok=True)
    (root / '.credentials.json').write_text('{"synthetic": true}')
    state = root / '.claude.json' if directory else home / '.claude.json'
    state.write_text(json.dumps({'oauthAccount': {'emailAddress': email, 'accountUuid': email},
                                'projects': {'/work': {'allowedTools': ['Read'], 'hasTrustDialogAccepted': True}},
                                'cachedExperimentData': {'private': 'not copied'}}))


def test_shared_stores_and_private_account_state(isolated_home):
    home = isolated_home
    native(home)
    source = home / '.claude'
    for name in ('projects', 'skills', 'file-history', 'plugins', 'todos', 'plans', 'agent-memory', 'new-user-store'):
        (source / name).mkdir()
    for name in ('settings.json', 'history.jsonl', 'remote-settings.json', 'policy-limits.json'):
        (source / name).write_text('{}')
    second = home / '.claude-work'
    native(home, second, 'work@example.test')
    result = accounts.prepare_shared_directory(second)
    for name in result['shared']:
        assert (second / name).is_symlink()
        assert (second / name).resolve() == (source / name).resolve()
    assert not (second / '.credentials.json').is_symlink()
    assert not (second / 'remote-settings.json').exists()
    state = json.loads((second / '.claude.json').read_text())
    assert state['oauthAccount']['emailAddress'] == 'work@example.test'
    assert state['projects']['/work']['allowedTools'] == ['Read']
    assert 'cachedExperimentData' in state  # its own, never copied from the other account
    assert accounts.prepare_shared_directory(second) == result


def test_conflicting_history_never_hidden(isolated_home):
    home = isolated_home
    native(home)
    (home / '.claude/projects').mkdir()
    (home / '.claude-work/projects').mkdir(parents=True)
    with pytest.raises(ValueError, match='preserve/migrate'):
        accounts.prepare_shared_directory(home / '.claude-work')
    assert not (home / '.claude-work/projects').is_symlink()


@pytest.mark.parametrize('name', ['settings.json.bak-222', 'settings.json.bak',
                                  'settings.json.backup.20261027', 'settings.json~',
                                  'OC-SENTINEL-DO-NOT-DELETE'])
def test_backup_artifacts_stay_private_and_do_not_block_switch(isolated_home, name):
    home = isolated_home
    native(home)
    second = home / '.claude-work'
    native(home, second, 'work@example.test')
    source_backup, own_backup = home / '.claude' / name, second / name
    source_backup.write_bytes(b'older personal settings')
    own_backup.write_bytes(b'newer work settings')
    result = accounts.prepare_shared_directory(second)
    assert name in result['private'] and name not in result['shared']
    assert not own_backup.is_symlink()
    assert source_backup.read_bytes() == b'older personal settings'
    assert own_backup.read_bytes() == b'newer work settings'
    assert accounts.prepare_shared_directory(second) == result
    from claude_account_acceptance import shared_folder_failures
    (home / '.claude/projects').mkdir()
    accounts.prepare_shared_directory(second)
    assert shared_folder_failures(home, second) == []


@pytest.mark.parametrize('own_lock', [True, False])
def test_oauth_refresh_lock_is_per_login_and_never_blocks_or_links(isolated_home, own_lock):
    """The CLI leaves an empty `.oauth_refresh.lock` directory in a login folder after refreshing
    that folder's token. The default folder's lock is not a store to share, and the account's
    own lock must neither block the switch preflight nor be replaced by a link to the default's."""
    home = isolated_home
    native(home)
    (home / '.claude/.oauth_refresh.lock').mkdir()
    (home / '.claude/projects').mkdir()
    second = home / '.claude-third'
    native(home, second, 'third@example.test')
    if own_lock:
        (second / '.oauth_refresh.lock').mkdir()
    plan = accounts.prepare_shared_directory(second, check_only=True)
    assert '.oauth_refresh.lock' in plan['private'] and '.oauth_refresh.lock' not in plan['shared']
    result = accounts.prepare_shared_directory(second)
    assert result == plan
    lock = second / '.oauth_refresh.lock'
    assert not lock.is_symlink()
    assert lock.is_dir() is own_lock
    assert (second / 'projects').is_symlink()
    from claude_account_acceptance import shared_folder_failures
    assert shared_folder_failures(home, second) == []


def test_shared_directory_check_is_read_only_even_with_missing_destination(isolated_home):
    home = isolated_home
    native(home)
    (home / '.claude/settings.json').write_text('{}')
    second = home / '.claude-work'
    plan = accounts.prepare_shared_directory(second, check_only=True)
    assert not second.exists()
    assert 'settings.json' in plan['shared']
    assert accounts.prepare_shared_directory(second) == plan


@pytest.mark.parametrize('conflict', ['projects', 'cache/changelog.md', '.claude.json'])
def test_shared_store_failure_is_found_before_closing_or_signalling_host(isolated_home, monkeypatch, conflict):
    home = isolated_home
    native(home)
    second = home / '.claude-work'
    native(home, second, 'work@example.test')
    (home / '.claude/projects').mkdir()
    if conflict == 'projects':
        (second / 'projects').mkdir()
    elif conflict == 'cache/changelog.md':
        (home / '.claude/cache').mkdir()
        (home / '.claude/cache/changelog.md').write_text('notes')
        (second / conflict).mkdir(parents=True)
    else:
        (second / conflict).write_text('malformed json')
    before = (second / '.claude.json').read_bytes()
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: {**accounts._folder_identity(second, {}), 'label': label})
    h = Harness([rec(10, owner='host', state='ready')])
    with pytest.raises(restart.RestartRefused):
        do_restart(h, home / 'state', account='work', close_idle=True)
    assert not h.kills and not h.starts
    assert 'close_input' not in h.client.methods
    assert not (second / 'projects').is_symlink()
    assert (second / '.claude.json').read_bytes() == before


def test_switch_with_distinct_backups_preserves_them_and_starts_replacement(isolated_home, monkeypatch):
    home = isolated_home
    native(home)
    second = home / '.claude-work'
    native(home, second, 'work@example.test')
    accounts._write(accounts.registry_path(), {'emails': {'personal': 'personal@example.test', 'work': 'work@example.test'}})
    for folder, value in ((home / '.claude', 'personal'), (second, 'work')):
        (folder / 'settings.json.bak-222').write_text(value)
    (home / '.claude/settings.json').write_text('{}')
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: {**accounts._folder_identity(second, {}), 'label': label})
    h = Harness([])
    report = do_restart(h, home / 'state', account='work')
    assert h.kills and h.starts == 1 and report['account']['label'] == 'work'
    assert (second / 'settings.json').is_symlink()
    assert (home / '.claude/settings.json.bak-222').read_text() == 'personal'
    assert (second / 'settings.json.bak-222').read_text() == 'work'


def test_default_is_unset_and_mapping_tracks_actual_login(isolated_home, monkeypatch):
    home = isolated_home
    native(home)
    accounts._write(accounts.registry_path(), {'emails': {'personal': 'personal@example.test', 'work': 'work@example.test'}})
    assert accounts.selected_account()['label'] == 'personal'
    assert 'CLAUDE_CONFIG_DIR' not in accounts.account_environment({'CLAUDE_CONFIG_DIR': '/evil'}, accounts.selected_account())
    native(home, email='work@example.test')
    assert accounts.selected_account()['label'] == 'work'
    monkeypatch.setattr(accounts, 'auth_status', lambda directory=None: {
        'email': 'work@example.test', 'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max'})
    assert accounts.resolve_account('work')['config_dir'] is None
    with pytest.raises(ValueError, match='no enrolled'):
        accounts.resolve_account('personal')


def test_transition_excludes_launch_and_competing_transition(tmp_path):
    with accounts.transition_lock(root=tmp_path):
        with pytest.raises(RuntimeError, match='transition in progress'):
            with accounts.transition_lock(root=tmp_path, shared=True):
                pytest.fail('must not enter')
        with pytest.raises(RuntimeError):
            with accounts.transition_lock(root=tmp_path):
                pytest.fail('must not enter')


def do_restart(harness, tmp_path, **kwargs):
    harness.state_root = str(tmp_path)
    return restart.guarded_restart(harness.client, state_root=tmp_path,
        witness_fn=harness.witness, clock=harness.clock, sleep=harness.sleep,
        kill_fn=harness.kill, starter=harness.starter, **kwargs)


def test_refused_switch_never_changes_selector(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: {'label': label, 'config_dir': None})
    accounts._write(accounts.selector_path(), {'label': 'personal', 'config_dir': None, 'epoch': 7})
    before = accounts.selector_path().read_bytes()
    h = Harness([rec(10, owner='host', state='ready', pending_message_uuids=['busy'])])
    with pytest.raises(restart.RestartRefused):
        do_restart(h, tmp_path / 'state', account='work', close_idle=True)
    assert accounts.selector_path().read_bytes() == before
    assert h.kills == []


def test_switch_commits_between_exit_and_start(tmp_path, monkeypatch):
    account = {**accounts.selected_account(), 'label': 'work'}
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: dict(account))
    h = Harness([])
    old_starter = h.starter
    def starter():
        assert h.kills
        assert accounts.selected_account()['epoch'] == 1
        assert accounts._read(accounts.selector_path())['label'] == 'work'
        return old_starter()
    h.starter = starter
    report = do_restart(h, tmp_path / 'state', account='work')
    assert report['account']['epoch'] == 1
    assert report['phases']['host_exit_observed']


def test_enrollment_default_matches_does_not_login_or_move_selector(monkeypatch):
    monkeypatch.setattr(accounts, 'auth_status', lambda directory=None: {'email': 'me@example.test', 'loggedIn': True})
    monkeypatch.setattr(accounts.subprocess, 'call', lambda *a, **k: pytest.fail('no default login'))
    assert accounts.enroll('personal', 'me@example.test')['config_dir'] is None
    assert not accounts.selector_path().exists()


def test_preflight_uses_deliberate_account_after_sanitization(monkeypatch):
    from claude_headless import host
    seen = []
    class Process:
        returncode = 0
        def __init__(self, args):
            self.args = args
        async def communicate(self):
            if '--version' in self.args:
                return b'Claude Code synthetic', b''
            return json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
                               'subscriptionType': 'max'}).encode(), b''
    async def spawn(*args, **kwargs):
        seen.append(kwargs['env'])
        return Process(args)
    monkeypatch.setattr(host.asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/inherited-wrong')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'synthetic-must-strip')
    account = {'label': 'work', 'config_dir': '/synthetic/work', 'identity': 'work', 'epoch': 2}
    result = asyncio.run(host.subscription_preflight(account))
    assert result['subscriptionType'] == 'max'
    assert all(env['CLAUDE_CONFIG_DIR'] == '/synthetic/work' for env in seen)
    assert all('ANTHROPIC_API_KEY' not in env for env in seen)


def test_native_atomic_housekeeping_replacement_does_not_prevent_switch(isolated_home):
    home = isolated_home
    native(home)
    source, second = home / '.claude', home / '.claude-work'
    (source / '.last-cleanup').write_text('canonical')
    (source / 'cache').mkdir()
    (source / 'cache/changelog.md').write_text('canonical notes')
    accounts.prepare_shared_directory(second)
    for name in ('.last-cleanup', 'cache/changelog.md'):
        (second / name).unlink()
        (second / name).write_text('native atomic replacement')
    accounts.prepare_shared_directory(second)
    assert (second / '.last-cleanup').is_symlink()
    assert (second / 'cache/changelog.md').is_symlink()
    assert (source / '.last-cleanup').read_text() == 'canonical'


def test_enroll_other_account_identifies_default_without_touching_it(isolated_home, monkeypatch):
    home = isolated_home
    native(home, email='work@example.test')
    (home / '.claude/projects').mkdir()
    accounts._write(accounts.registry_path(), {'emails': {'work': 'work@example.test'}})
    before = {path: path.read_bytes() for path in (home / '.claude/.credentials.json', home / '.claude.json')}
    def auth(directory=None):
        return {'email': 'personal@example.test' if directory else 'work@example.test',
                'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max'}
    def login(argv, *, env):
        assert env['CLAUDE_CONFIG_DIR'] == str(home / '.claude-personal')
        assert argv[-1] == 'personal@example.test'
        native(home, env['CLAUDE_CONFIG_DIR'], 'personal@example.test')
        return 0
    monkeypatch.setattr(accounts, 'auth_status', auth)
    monkeypatch.setattr(accounts.subprocess, 'call', login)
    result = accounts.enroll('personal', 'personal@example.test')
    assert result['label'] == 'personal'
    assert accounts._read(accounts.registry_path())['emails'] == {
        'personal': 'personal@example.test', 'work': 'work@example.test'}
    assert accounts.resolve_account('work')['config_dir'] is None
    assert accounts.resolve_account('personal')['config_dir'] == str(home / '.claude-personal')
    assert accounts.selected_account()['label'] == 'work'
    assert not accounts.selector_path().exists()
    assert all(path.read_bytes() == data for path, data in before.items())


def fake_native_status(directory=None):
    state = Path(directory) / '.claude.json' if directory else Path.home() / '.claude.json'
    email = json.loads(state.read_text()).get('oauthAccount', {}).get('emailAddress')
    return {'email': email, 'loggedIn': bool(email), 'authMethod': 'claude.ai', 'subscriptionType': 'max'}


def test_third_and_further_enrollment_preserve_existing_mapping_and_selector(isolated_home, monkeypatch):
    home = isolated_home
    native(home)
    work = home / '.claude-work'
    native(home, work, 'work@example.test')
    (home / '.claude/projects').mkdir()
    initial = {'emails': {'personal': 'personal@example.test', 'work': 'work@example.test'},
               'directories': [str(work)]}
    accounts._write(accounts.registry_path(), initial)
    accounts._write(accounts.selector_path(), {**accounts._folder_identity(work, initial), 'epoch': 3})
    selector = accounts.selector_path().read_bytes()
    private = {path: path.read_bytes() for path in (
        home / '.claude/.credentials.json', home / '.claude.json', work / '.credentials.json', work / '.claude.json')}
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)
    calls = []

    def login(argv, *, env):
        calls.append(argv)
        native(home, env['CLAUDE_CONFIG_DIR'], argv[-1])
        return 0

    monkeypatch.setattr(accounts.subprocess, 'call', login)
    for label in ('third', 'fourth-4', '5'):
        result = accounts.enroll(label, label + '@example.test')
        assert result['config_dir'] == str(home / ('.claude-' + label))
        assert (Path(result['config_dir']) / 'projects').resolve() == home / '.claude/projects'
        assert accounts.resolve_account(label)['label'] == label
        assert accounts.resolve_account(label)['config_dir'] == result['config_dir']
    registry = accounts._read(accounts.registry_path())
    assert all(registry['emails'][label] == email for label, email in initial['emails'].items())
    assert registry['directories'] == [str(home / ('.claude-' + label)) for label in ('work', 'third', 'fourth-4', '5')]
    assert accounts.account_labels() == ['personal', 'work', 'third', 'fourth-4', '5']
    status = accounts.status()
    assert [row['label'] for row in status['accounts']] == accounts.account_labels()
    assert status['active']['label'] == 'work' and status['active']['epoch'] == 3
    assert len(calls) == 3 and accounts.selector_path().read_bytes() == selector
    assert all(path.read_bytes() == data for path, data in private.items())


def test_enrollment_never_infers_an_unmapped_default_label(isolated_home, monkeypatch):
    native(isolated_home, email='unknown@example.test')
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)

    def login(argv, *, env):
        native(isolated_home, env['CLAUDE_CONFIG_DIR'], argv[-1])
        return 0

    monkeypatch.setattr(accounts.subprocess, 'call', login)
    accounts.enroll('third', 'third@example.test')
    assert accounts._read(accounts.registry_path())['emails'] == {'third': 'third@example.test'}
    assert accounts.account_labels() == ['default', 'third']
    assert accounts.resolve_account('default')['config_dir'] is None
    assert accounts.selected_account()['label'] == 'default'


@pytest.mark.parametrize('label', ['third', 'max-4', '7', 'a'])
def test_enrollment_cli_accepts_new_labels_without_fixed_choices(monkeypatch, capsys, label):
    import oc_claude_accounts
    monkeypatch.setattr(accounts, 'enroll', lambda name, email: {'label': name, 'email': email})
    assert oc_claude_accounts.main(['enroll', label, '--email', 'new@example.test']) == 0
    assert json.loads(capsys.readouterr().out)['label'] == label
    assert restart.build_parser().parse_args(['--account', label]).account == label


@pytest.mark.parametrize('label', ['', '../third', 'Third', 'a_b', '/tmp/login', 'a b'])
def test_account_label_grammar_is_shared_and_never_opens_a_login(monkeypatch, label):
    monkeypatch.setattr(accounts, 'auth_status', lambda *a: pytest.fail('no native call for malformed label'))
    assert not accounts.valid_label(label)
    with pytest.raises(ValueError, match='lowercase letters'):
        accounts.enroll(label, 'third@example.test')
    with pytest.raises(ValueError, match='lowercase letters'):
        accounts.resolve_account(label)


def test_third_switch_uses_existing_exit_commit_start_order(isolated_home, monkeypatch):
    native(isolated_home)
    work, third = isolated_home / '.claude-work', isolated_home / '.claude-third'
    native(isolated_home, work, 'work@example.test')
    native(isolated_home, third, 'third@example.test')
    registry = {'emails': {name: name + '@example.test' for name in ('personal', 'work', 'third')},
                'directories': [str(work), str(third)]}
    accounts._write(accounts.registry_path(), registry)
    accounts._write(accounts.selector_path(), {**accounts._folder_identity(work, registry), 'epoch': 3})
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)
    h = Harness([])
    report = do_restart(h, isolated_home / 'state', account='third')
    assert h.kills and h.starts == 1
    assert report['account']['label'] == 'third' and report['account']['epoch'] == 4
    assert report['phases']['host_exit_observed']
    assert accounts.selected_account()['label'] == 'third'
    assert accounts._read(accounts.registry_path()) == registry


def test_unknown_switch_target_never_signals_host(isolated_home, monkeypatch):
    native(isolated_home)
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)
    h = Harness([])
    with pytest.raises(restart.RestartRefused, match='not enrolled'):
        do_restart(h, isolated_home / 'state', account='not-enrolled')
    assert not h.kills and not h.starts and not accounts.selector_path().exists()


def test_third_enrollment_keeps_work_default_and_personal_mapping(isolated_home, monkeypatch):
    native(isolated_home, email='work@example.test')
    personal = isolated_home / '.claude-personal'
    native(isolated_home, personal, 'personal@example.test')
    emails = {'personal': 'personal@example.test', 'work': 'work@example.test'}
    accounts._write(accounts.registry_path(), {'emails': emails, 'directories': [str(personal)]})
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)

    def login(argv, *, env):
        native(isolated_home, env['CLAUDE_CONFIG_DIR'], argv[-1])
        return 0

    monkeypatch.setattr(accounts.subprocess, 'call', login)
    accounts.enroll('third', 'third@example.test')
    assert accounts._read(accounts.registry_path())['emails'] == {**emails, 'third': 'third@example.test'}
    assert accounts.selected_account()['label'] == 'work'
    assert accounts.resolve_account('personal')['config_dir'] == str(personal)
    assert accounts.resolve_account('work')['config_dir'] is None


def test_acceptance_cli_accepts_third_label(monkeypatch, capsys):
    import claude_account_acceptance as acceptance
    seen = []
    monkeypatch.setattr(acceptance, 'run_live', lambda label: (
        seen.append(label) or {'mode': 'live', 'label': label, 'config_dir': '/synthetic/third',
                               'identity': 'third', 'folder_failures': [], 'rows': []}, None))
    assert acceptance.main(['--live', '--label', 'third', '--json']) == 0
    assert seen == ['third'] and json.loads(capsys.readouterr().out)['label'] == 'third'


def test_status_lists_registry_labels_and_default_not_an_unmapped_extra(isolated_home, monkeypatch):
    native(isolated_home)
    old = isolated_home / '.claude-old'
    native(isolated_home, old, 'unregistered@example.test')
    accounts._write(accounts.registry_path(), {
        'emails': {'personal': 'personal@example.test', 'third': 'third@example.test'},
        'directories': [str(old)]})
    monkeypatch.setattr(accounts, 'auth_status', fake_native_status)
    result = accounts.status()
    assert [row['label'] for row in result['accounts']] == ['personal', 'third']
    assert result['accounts'][1]['auth']['loggedIn'] is False
    assert accounts.account_labels() == ['personal', 'third']


@pytest.mark.parametrize('name,admitted', [('max', True), ('ultra', True), ('Ultra', True), ('pro', False), (None, False)])
def test_max_plan_admits_the_renamed_ultra(name, admitted):
    """Anthropic renamed Max to Ultra: auth status may say either for the same login."""
    from claude_headless.accounts import max_plan
    assert max_plan(name) is admitted


def test_the_account_status_read_is_one_fast_attempt_and_use_waits_out_a_restart(monkeypatch):
    """§10.3: status stays a fast read; `use` is an explicit control that opts into the required connect wait."""
    import oc_claude_accounts as cli
    seen = []

    class Host:
        health = {"default_account_switch": True}

        def call(self, method, **kw):
            seen.append(("call", method, kw.get("wait")))
            return ({"running_accounts_available": True, "running_accounts": [{"label": "personal"}]}
                    if method == "account_status" else {"changed": True})

    def connect(*args, **kw):
        seen.append(("connect", None, kw.get("wait")))
        return Host()

    monkeypatch.setattr(cli, "connect", connect)
    monkeypatch.setattr(cli.accounts, "status", lambda: {"active": "personal", "accounts": []})
    assert cli.status()["running_accounts_available"] is True
    assert cli.use("personal") == {"changed": True}
    assert seen == [("connect", None, False), ("call", "account_status", False),
                    ("connect", None, True), ("call", "use_account", None)]


def test_a_host_that_accepts_but_never_answers_cannot_stall_the_status_read(monkeypatch):
    """A restarting or busy host answers within the status budget or reads as unavailable: never a stalled read
    that the Manager App's 20 s cap turns into every login reading unknown."""
    import socket
    import tempfile
    import time
    import oc_claude_accounts as cli
    folder = Path(tempfile.mkdtemp(prefix='oc-status-'))
    path = folder / 'host.sock'
    silent = socket.socket(socket.AF_UNIX)
    silent.bind(str(path))
    silent.listen(4)  # the kernel completes the connect; nothing ever reads the request or replies
    try:
        monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(path))
        monkeypatch.setattr(cli, 'HOST_STATUS_BUDGET', 0.4)
        monkeypatch.setattr(cli.accounts, 'status', lambda: {'active': 'personal', 'accounts': []})
        started = time.monotonic()
        result = cli.status()
        assert time.monotonic() - started < 3
        assert result['running_accounts_available'] is False and result['running_accounts'] == []
        assert result['default_for_new_work'] == 'personal'
    finally:
        silent.close()


def test_status_prints_compact_text_by_default_and_full_json_with_flag(monkeypatch, capsys):
    import oc_claude_accounts as cli
    sample = {
        'active': {'label': 'personal', 'epoch': 19},
        'default_for_new_work': {'label': 'personal', 'epoch': 19},
        'running_accounts_available': True,
        'running_accounts': [{'label': 'personal', 'count': 24}, {'label': 'third', 'count': 3}],
        'accounts': [
            {'label': 'personal', 'email': 'p@example.test',
             'login': {'state': 'ready', 'window_start_at': '2026-12-30T21:12:32Z', 'warning': None},
             'annual_enrollment': {'phase': 'stored', 'deadline': '2027-12-06T04:45:08Z'}},
            {'label': 'third', 'email': 't@example.test',
             'login': {'state': 'expiring', 'window_start_at': '2026-12-09T00:00:00Z',
                       'warning': 'Claude third: renew soon'},
             'annual_enrollment': {'phase': 'revoked', 'warning': 'Claude third: annual token revoked'}},
        ],
    }
    monkeypatch.setattr(cli, 'status', lambda: sample)
    assert cli.main(['status']) == 0
    out = capsys.readouterr().out
    assert out.startswith('Claude accounts · default for new work: personal (epoch 19) · running: personal (24), third (3)')
    assert '* personal   p@example.test' in out and 'cutoff 2026-12-30' in out and 'annual stored (→2027-12-06)' in out
    assert '  third      t@example.test' in out and '3 running' in out
    assert '⚠️ Claude third: renew soon' in out and '⚠️ Claude third: annual token revoked' in out
    assert '{' not in out and len(out.encode('utf-8')) < 600

    assert cli.main(['status', '--json']) == 0
    assert json.loads(capsys.readouterr().out) == sample

    # Unavailable running accounts stay explicitly unavailable, never empty
    monkeypatch.setattr(cli, 'status', lambda: {**sample, 'running_accounts_available': False, 'running_accounts': []})
    assert cli.main(['list']) == 0
    assert 'running: unavailable' in capsys.readouterr().out
