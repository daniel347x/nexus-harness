"""Claude accounts in the App (claude_accounts.py): the core selector, Room's login rows, Unit 3's restart.

No host, no native auth, no store and no child: the core status read, the Room read, the selection act and
the restart command are injected. server.py's account routes are C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_accounts  # noqa: E402

CLOCK = 1800000000.0
CORE = {
    'selected': {'label': 'work', 'epoch': 5, 'identity': 'opaque-identity-hash', 'email': 'work@example.test'},
    'accounts': [{'label': 'personal'}, {'label': 'work'}],
}
HEALTH = {'status': 'ready', 'accounts': [
    {'label': 'personal', 'status': 'ready', 'checked_at': '2027-01-15T07:00:00Z',
     'login_expires_at': '2027-02-01T00:00:00Z', 'detail': 'sign-in ends between two dates'},
    {'label': 'work', 'status': 'signed_out', 'checked_at': '2027-01-15T07:01:00Z',
     'login_expires_at': None, 'detail': 'sign in again'},
]}
SIGNINS = {'signins': [{'label': 'personal', 'signed_in_at': '2027-01-01T00:00:00Z'}]}


class FakeStore:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeRoom:
    def __init__(self, health=None, signins=None, sessions=None, answer=None):
        self.health = health if health is not None else HEALTH
        self.signins = signins if signins is not None else SIGNINS
        self.sessions = sessions if sessions is not None else [
            {'id': 's1', 'engine': 'claude', 'login': 'personal'},
            {'id': 's2', 'engine': 'claude', 'login': None},
            {'id': 's3', 'engine': 'opencode', 'login': None},
        ]
        self.answer = answer
        self.calls = []
        self.store = FakeStore()

    def login_watch_health(self):
        self.calls.append('login_watch_health')
        return self.answer or {'ok': True, 'data': self.health}

    def login_signins(self):
        self.calls.append('login_signins')
        return self.answer or {'ok': True, 'data': self.signins}

    def running_sessions(self, *, engine=None):  # §2.2 Room.running_sessions
        self.calls.append(('running_sessions', engine))
        items = [row for row in self.sessions if engine is None or row.get('engine') == engine]
        return self.answer or {'ok': True, 'items': items}


class LegacyRoom:
    """A checkout before Unit 3 3l: the login readers do not exist yet."""

    def __init__(self):
        self.store = FakeStore()

    def running_sessions(self):
        return {'ok': True, 'items': []}


def owner(room=None, core=None, use=None, run=None, config_path=None):
    return claude_accounts.AccountSwitch(
        core_status=lambda: core or CORE, room=lambda: room or FakeRoom(),
        use_selection=use or (lambda label: {'changed': True, 'account': {
            'label': 'work', 'epoch': 6, 'identity': 'opaque-identity-hash'}}),
        run_restart=run, clock=lambda: CLOCK, config_path=config_path)


def test_status_projects_the_selector_every_label_and_room_login_rows():
    room = FakeRoom()
    payload = owner(room).status()
    assert payload['schemaVersion'] == 1 and payload['backend'] == 'claude-accounts'
    assert payload['selected'] == {'label': 'work', 'epoch': 5,
                                   'identity': {'email': 'work@example.test'},
                                   'signed_in_at': None}
    rows = {row['label']: row for row in payload['accounts']}
    assert rows['personal']['login'] == {'status': 'ready', 'checked_at': '2027-01-15T07:00:00Z',
                                         'login_expires_at': '2027-02-01T00:00:00Z',
                                         'detail': 'sign-in ends between two dates',
                                         'signed_in_at': '2027-01-01T00:00:00Z'}
    assert rows['work']['login']['status'] == 'signed_out' and rows['work']['active'] is True
    assert rows['personal']['active'] is False
    assert payload['running_accounts'] == [{'label': 'personal', 'count': 1}]
    assert payload['running_accounts_available'] is False and payload['running_accounts_unrecorded'] == 1
    assert room.calls == ['login_watch_health', 'login_signins',
                          ('running_sessions', 'claude'), ('running_sessions', 'antigravity')]  # §2.2
    assert room.store.closed is True


def test_a_room_without_the_login_producers_is_unavailable_by_name():
    with pytest.raises(claude_accounts.AccountError) as caught:
        owner(LegacyRoom()).status()
    assert caught.value.code == 503 and 'Room.login_watch_health' in str(caught.value)


def test_a_room_answer_that_is_not_ok_is_unavailable_by_name():
    with pytest.raises(claude_accounts.AccountError, match='login_watch_health'):
        owner(FakeRoom(answer={'ok': False, 'message': 'unknown_coverage: login tables missing'})).status()


def test_a_failed_room_open_is_unavailable_by_name():
    reader = claude_accounts.AccountSwitch(core_status=lambda: CORE,
                                           room=lambda: (_ for _ in ()).throw(OSError('no engine store')))
    with pytest.raises(claude_accounts.AccountError, match='OSError'):
        reader.status()


def test_public_status_never_carries_a_folder_token_or_hash():
    payload = {'selected': {'label': 'work', 'epoch': 7,
                            'identity': {'email': 'w@example.test', 'plan': 'max',
                                         'accessToken': 'secret', 'refreshToken': 'secret'}},
               'accounts': [{'label': 'personal', 'config_dir': '/home/daniel347x/.claude',
                             'folder': '/home/daniel347x/.claude', 'identity': 'opaque-hash',
                             'auth': {'subscriptionType': 'max', 'loggedIn': True}},
                            {'label': 'work', 'config_dir': '/home/daniel347x/.claude-work'}],
               'logins': HEALTH, 'signins': SIGNINS}
    reading = claude_accounts.public_status(payload)
    text = json.dumps(reading)
    assert reading['selected']['epoch'] == 7
    assert reading['selected']['identity']['email'] == 'w@example.test'
    assert 'opaque-hash' not in text and '/home/daniel347x' not in text and 'secret' not in text
    personal = next(row for row in reading['accounts'] if row['label'] == 'personal')
    assert personal['identity'] == {'plan': 'max', 'loggedIn': True}


@pytest.mark.parametrize('overall,expected', [
    ('not_recorded', 'not_recorded'), ('unknown', 'unknown'), ('ready', 'unknown')])
def test_the_registry_status_decides_what_an_absent_login_row_means(overall, expected):
    payload = {'selected': {'label': 'work', 'epoch': 1}, 'accounts': [{'label': 'third'}],
               'logins': {'status': overall, 'accounts': []}, 'signins': {'signins': []}}
    login = claude_accounts.public_status(payload)['accounts'][0]['login']
    assert login['status'] == expected and login['signed_in_at'] is None


def test_the_selected_label_the_registry_omits_is_still_reported():
    payload = {'selected': {'label': 'third', 'epoch': 2, 'email': 'third@example.test'},
               'accounts': [{'label': 'work'}], 'logins': HEALTH, 'signins': SIGNINS}
    reading = claude_accounts.public_status(payload)
    assert [row['label'] for row in reading['accounts']] == ['work', 'third']
    assert reading['accounts'][1]['active'] is True


def test_a_payload_without_a_selected_label_is_unusable():
    assert claude_accounts.public_status({'accounts': [{'label': 'work'}]}) is None
    assert claude_accounts.public_status(['work']) is None
    assert claude_accounts.public_status({}) is None


def test_use_calls_unit_threes_commit_selection_directly_and_lazily(monkeypatch):
    import claude_headless.accounts as core
    calls = []
    store = FakeStore()
    monkeypatch.setattr(claude_accounts, 'resolve_account',
                        lambda label, *, accept_lapsed: {'label': label, 'config_dir': '/f', 'identity': 'id'})
    monkeypatch.setattr(claude_accounts, 'selected_account',
                        lambda: {'label': 'other', 'config_dir': '/o', 'identity': 'oid', 'epoch': 1})
    monkeypatch.setattr(claude_accounts.Store, 'open', lambda: store)
    monkeypatch.setattr(core, 'commit_selection',
                        lambda target, expected_version, **kw: calls.append((target, expected_version, kw))
                        or {**target, 'epoch': 2})
    answer = claude_accounts.AccountSwitch().use('work')
    assert calls == [({'label': 'work', 'config_dir': '/f', 'identity': 'id'}, 1,
                      {'store': store, 'accept_lapsed': True})]
    assert store.closed is True
    assert answer['selected']['epoch'] == 2 and answer['changed'] is True


@pytest.mark.parametrize("access", ["lapsed", "grant_expired"])
def test_rev4_c29_app_default_uses_real_selection_owner(tmp_path, monkeypatch, access):
    import json
    from pathlib import Path
    from claude_headless import accounts as core
    from engine.login import schema
    from engine.store import Store as CoreStore
    from engine.room import Room as CoreRoom

    folder = tmp_path / "login"
    folder.mkdir()
    (folder / ".credentials.json").write_text(json.dumps({
        "claudeAiOauth": {"accessToken": "idle", "expiresAt": 1},
    }))
    email = "app@example.invalid"
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({
        "emails": {"idle": email}, "scopes": {"idle": "acct/org"},
        "folders": {"idle": str(folder)}, "directories": [str(folder)],
    }))
    db = tmp_path / "engine.sqlite3"
    with CoreStore.open(db, create=True) as store:
        schema.ensure(store)
    original_open = CoreStore.open
    def open_store():
        return original_open(db)
    monkeypatch.setattr(claude_accounts.Store, "open", open_store)
    original_resolve = core.resolve_account
    original_commit = core.commit_selection
    def read_auth(d):
        return {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                "subscriptionType": "max", "email": email,
                "loginExpiresAt": "2030-01-01T00:00:00Z" if access == "lapsed" else "2020-01-01T00:00:00Z"}
    def profile(d, **kwargs):
        return core.read_provider_profile(d, fetch=lambda *a: pytest.fail("A lapsed token was sent."), **kwargs)
    def resolve(label, **kwargs):
        return original_resolve(label, registry_file=reg, auth_reader=read_auth, profile_reader=profile, **kwargs)
    def commit(target, version, **kwargs):
        return original_commit(target, version, registry_file=reg, auth_reader=read_auth, profile_reader=profile, **kwargs)
    def selected():
        with original_open(db) as store:
            return CoreRoom.over(store).login_selection()["data"]
    monkeypatch.setattr(claude_accounts, "resolve_account", resolve)
    monkeypatch.setattr(claude_accounts, "selected_account", selected)
    monkeypatch.setattr(core, "commit_selection", commit)
    if access == "lapsed":
        answer = claude_accounts._commit_default("idle")
        assert answer["account"]["access"] == "lapsed"
        assert answer["account"]["scope"] == "acct/org"
        assert selected()["label"] == "idle"
    else:
        with pytest.raises(claude_accounts.AccountError) as exc:
            claude_accounts.AccountSwitch().use("idle")
        assert exc.value.code == 409
        assert "login_grant_expired" in str(exc.value)


def test_selecting_the_already_selected_account_writes_nothing(monkeypatch):
    import claude_headless.accounts as core
    monkeypatch.setattr(claude_accounts, 'resolve_account',
                        lambda label, *, accept_lapsed: {'label': label, 'config_dir': None, 'identity': 'id'})
    monkeypatch.setattr(claude_accounts, 'selected_account',
                        lambda: {'label': 'work', 'config_dir': None, 'identity': 'id', 'epoch': 5})
    monkeypatch.setattr(core, 'commit_selection', lambda *a, **k: pytest.fail('the selector is already this account'))
    answer = claude_accounts.AccountSwitch().use('work')
    assert answer['changed'] is False and answer['selected']['epoch'] == 5


def test_a_checkout_without_commit_selection_refuses_by_name(monkeypatch):
    import claude_headless.accounts as core
    monkeypatch.setattr(claude_accounts, 'resolve_account', lambda label: {'label': label})
    monkeypatch.setattr(claude_accounts, 'selected_account', lambda: {'label': 'other'})
    monkeypatch.delattr(core, 'commit_selection', raising=False)
    with pytest.raises(claude_accounts.AccountError) as caught:
        claude_accounts.AccountSwitch().use('work')
    assert caught.value.code == 503 and 'commit_selection' in str(caught.value)


def test_use_is_one_default_selection_through_the_core_act():
    calls = []

    def selection(label):
        calls.append(label)
        return {'changed': True, 'account': {'label': label, 'epoch': 6, 'identity': 'opaque-hash'}}

    answer = owner(use=selection).use('work')
    assert calls == ['work']
    assert answer['action'] == 'default_only' and answer['changed'] is True and answer['restarted'] is False
    assert answer['selected'] == {'label': 'work', 'epoch': 6, 'identity': {}}
    assert answer['default_for_new_work'] == answer['selected']


@pytest.mark.parametrize('error,code', [(ValueError('not enrolled'), 409), (RuntimeError('transition in progress'), 503)])
def test_a_refused_or_unavailable_selection_answers_by_name(error, code):
    def selection(label):
        raise error
    with pytest.raises(claude_accounts.AccountError) as caught:
        owner(use=selection).use('work')
    assert caught.value.code == code and str(caught.value) == str(error)


@pytest.mark.parametrize('label', ['', 'Work', '../work', None, 12])
def test_use_validates_the_label_before_the_core_act(label):
    with pytest.raises(claude_accounts.AccountError) as caught:
        owner(use=lambda name: pytest.fail('no selection for an invalid label')).use(label)
    assert caught.value.code == 400


def test_a_selection_that_answers_no_account_is_unavailable():
    with pytest.raises(claude_accounts.AccountError, match='without its chosen account'):
        owner(use=lambda label: {'changed': True}).use('work')


def test_switch_runs_unit_threes_command_and_answers_the_host_operation_record(monkeypatch):
    seen = []

    def run(account, operation_id, expected_active):
        seen.append((account, operation_id, expected_active))
        return SimpleNamespace(returncode=0, stdout='warm restart ready', stderr='')

    reader = owner(run=run)
    record = {'id': 'op-00001', 'phase': 'ready', 'account': 'work'}
    monkeypatch.setattr(reader, 'operation_record', lambda operation_id: record)
    body, code = reader.switch('work', 'op-00001', 'personal')
    assert code == 200 and body['operation'] == record and body['exitCode'] == 0
    assert seen == [('work', 'op-00001', 'personal')]


def test_a_command_that_refuses_before_any_operation_records_nothing_and_is_named(monkeypatch):
    def run(account, operation_id, expected_active):
        return SimpleNamespace(returncode=2, stdout='', stderr='usage: claude_restart\nunrecognized arguments: --account')

    reader = owner(run=run)
    monkeypatch.setattr(reader, 'operation_record', lambda operation_id: None)
    with pytest.raises(claude_accounts.AccountError) as caught:
        reader.switch('work', 'op-00001')
    assert caught.value.code == 502 and 'usage: claude_restart' in str(caught.value)


def test_an_exit_zero_without_a_recorded_operation_reads_not_known(monkeypatch):
    def run(account, operation_id, expected_active):
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    reader = owner(run=run)
    monkeypatch.setattr(reader, 'operation_record', lambda operation_id: None)
    body, code = reader.switch('work', 'op-00001')
    assert code == 200 and body['operation'] == {'id': 'op-00001', 'phase': 'not known'}


@pytest.mark.parametrize('account,operation_id', [('', 'op-00001'), ('Work', 'op-00001'),
                                                  ('work', 'short'), ('work', 'with space'), ('work', None)])
def test_switch_validates_its_inputs_before_running_anything(account, operation_id):
    with pytest.raises(claude_accounts.AccountError) as caught:
        owner(run=lambda *args: pytest.fail('no command for invalid input')).switch(account, operation_id)
    assert caught.value.code == 400


def test_operation_reports_the_recorded_operation_or_none(monkeypatch):
    reader = owner()
    monkeypatch.setattr(reader, 'operation_record', lambda operation_id: {'id': operation_id, 'phase': 'ready'})
    assert reader.operation('op-00001') == {'schemaVersion': 1, 'backend': 'claude-accounts',
                                        'status': 'operation', 'operation': {'id': 'op-00001', 'phase': 'ready'}}
    monkeypatch.setattr(reader, 'operation_record', lambda operation_id: None)
    assert reader.operation('op-00001')['status'] == 'none'


def test_the_module_has_no_private_switch_store_or_pid_witness():
    source = Path(claude_accounts.__file__).read_text(encoding='utf-8')
    for name in ('claude-account-switch.json', 'claude-account-switch.log', 'STATUS_TTL', 'PENDING_TTL',
                 'STATUS_TIMEOUT', 'RESTART_TIMEOUT', '_proc_start', '_read_lifecycle', 'sqlite3'):
        assert name not in source, name


def test_status_emits_configured_warning_thresholds_from_private_config(tmp_path):
    cfg = tmp_path / '.oc_config.json'
    cfg.write_text(json.dumps({
        'claude_login_warn_lead_s': 86400,
        'claude_signin_reminder_days': 7,
    }), encoding='utf-8')
    payload = owner(config_path=cfg).status()
    assert payload['claude_login_warn_lead_s'] == 86400
    assert payload['claude_signin_reminder_days'] == 7


@pytest.mark.parametrize('raw_content', [
    None,
    'not-json',
    '[]',
    json.dumps({}),
    json.dumps({'claude_login_warn_lead_s': 0, 'claude_signin_reminder_days': -1}),
    json.dumps({'claude_login_warn_lead_s': True, 'claude_signin_reminder_days': False}),
    json.dumps({'claude_login_warn_lead_s': '86400', 'claude_signin_reminder_days': None}),
])
def test_status_emits_none_for_absent_or_invalid_warning_thresholds_never_defaults(tmp_path, raw_content):
    cfg = tmp_path / '.oc_config.json'
    if raw_content is not None:
        cfg.write_text(raw_content, encoding='utf-8')
    payload = owner(config_path=cfg).status()
    assert payload['claude_login_warn_lead_s'] is None
    assert payload['claude_signin_reminder_days'] is None


def test_public_status_passes_valid_thresholds_and_rejects_non_positive_or_non_finite():
    payload = {
        'selected': {'label': 'work', 'epoch': 1},
        'accounts': [{'label': 'work'}],
        'logins': HEALTH,
        'signins': SIGNINS,
        'claude_login_warn_lead_s': 43200.5,
        'claude_signin_reminder_days': float('inf'),
    }
    reading = claude_accounts.public_status(payload)
    assert reading['claude_login_warn_lead_s'] == 43200.5
    assert reading['claude_signin_reminder_days'] is None
