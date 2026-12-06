"""The Manager App's Claude accounts, offline: CLI status, private renewal and the durable switch."""

import scratch_settings
import contextlib
import http.client
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import urllib.error
import urllib.request
import pytest
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import claude_accounts
import server
from test_claude_annual_enrollment import (
    LINK as ANNUAL_TEST_LINK, assert_private, home as annual_home, private_code, provider as annual_provider,
)

RENEW = '/api/claude/account-renewal'
TEST_LINK = 'https://claude.com/cai/oauth/authorize?code=true&state=synthetic-browser-link'
METER_NOW = 1_800_000_000
METER_REVISION = 'a' * 32
ANNUAL_METER_WIRE = Path(__file__).with_name('fixtures') / 'claude-annual-meter.json'


def meter_wire():
    """Raw focused usage envelope from producer 44febe22's offline field checks, not pane JSON."""
    return json.loads(ANNUAL_METER_WIRE.read_text(encoding='utf-8'))


class ProviderCache(server.UsageReadings):
    """A Claude/GPT-only test cache: the Neon batch never starts, so provider job counts stay isolated."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.neon = server.NeonUsage(clock=self.clock, start=lambda work: None, run=lambda: [])


def neon_reading(measurement='manual', label='personal', percent=37.5, observed_at=900.0,
                 attribution=None, active=None):
    """One normalized Neon subscription reading shaped for the App's positive projection."""
    manual = ({'taken_at': observed_at, 'observed_at': observed_at, 'taken_by': 'operator',
               'source_record': '[ap:TEST]',
               'windows': {'weekly': {'allowance_usd': 20.0, 'resets_at': 7200.0}}} if measurement == 'manual' else None)
    return {
        'id': 'neon:' + label, 'provider': 'neon',
        'account': {'label': label, 'identity': label + '@example.test', 'active': active,
                    'binding': 'operator label; active native login unproven', 'plan': 'Ultra $200 (assumed)'},
        'ok': True, 'status': 'ok', 'stale': False, 'source': 'agy usage --json · native quota',
        'observed_at': observed_at, 'age_seconds': 0.0, 'error': None,
        'windows': [{'id': 'weekly', 'label': 'weekly', 'kind': 'weekly', 'unit': 'usd',
                     'used': 12.5, 'limit': 20.0, 'remaining': 7.5, 'percent_used': percent,
                     'resets_at': 7200.0, 'reset_semantics': 'timestamp', 'scope': 'product', 'model': None}],
        'provider_data': {'measurement': measurement,
                          'observation_state': 'pooled' if measurement == 'pooled_estimate' else 'current',
                          'expired_windows': [], 'next_read_at': 3600.0, 'manual_reading': manual,
                          'reset_sources': {'weekly': 'Google hand reading'},
                          'attribution': attribution,
                          'registry_path': '/home/daniel347x/.config/PRIVATE-NEON.json',
                          'access_token': 'SECRET-NEON-TOKEN'},
    }


def meter_accounts(monkeypatch, selector, revision):
    """Leave the real pane public projection in place; neither native store nor process is opened."""
    from claude_headless import accounts, annual_enrollment

    monthly = []

    def resolve(label):
        monthly.append(label)
        raise ValueError(f'no enrolled native Max login currently holds {label}')

    def enrollment(label):
        if label != 'third' or not revision[0]:
            return {'label': label, 'phase': 'not_enrolled'}
        return {'label': label, 'phase': 'stored', 'revision': revision[0],
                'minted_at': '2026-12-01T00:00:00Z', 'deadline': '2027-12-01T00:00:00Z'}

    monkeypatch.setattr(accounts, 'selected_account', lambda: dict(selector))
    monkeypatch.setattr(accounts, 'resolve_account', resolve)
    monkeypatch.setattr(annual_enrollment, 'status', enrollment)
    monkeypatch.setattr(claude_accounts, 'account_labels', lambda: ['personal', 'work', 'third'])
    return monthly


def login_health(label, state='expiring', **changes):
    return {'label': label, 'state': state, 'logged_in': state != 'signed_out', 'auth_method': 'claude.ai',
            'window_start_at': '2027-06-01T12:30:00Z', 'expires_at': '2027-06-04T12:30:00Z',
            **changes}


def renewal_args(action, *, label='third', key='fixture-flow-1', mode='monthly', **extra):
    return {'schemaVersion': 1, 'backend': 'claude', 'action': action, 'account': label,
            'mode': mode, 'flowId': key, **extra}


def test_default_only_independent_of_restart_and_private_projection(tmp_path):
    facts = {'active': {'label': 'work', 'epoch': 5}, 'accounts': [{'label': 'work'}],
             'running_accounts_available': True,
             'running_accounts': [{'label': 'personal', 'identity': 'privatehash', 'config_dir': '/private', 'epoch': 4, 'count': 2}]}
    calls = []
    selector = claude_accounts.AccountSwitch(state_path=tmp_path / 'state.json',
        run_status=lambda: pytest.fail('default action never waits for a separate status read'),
        run_use=lambda label: calls.append(label) or {'action': 'default_only', 'changed': True,
                'account': facts['active'], 'running_accounts': facts['running_accounts']})
    selector.operation = lambda: pytest.fail('pending restart must never gate a default choice')
    answer = selector.use('work')
    assert calls == ['work']
    assert answer['default_for_new_work']['label'] == 'work'
    assert answer['running_accounts'][0] == {'label': 'personal', 'identity': {}, 'epoch': 4, 'count': 2}
    assert answer['restarted'] is False
    assert 'private' not in json.dumps(answer)


def test_default_only_old_host_never_restarts(tmp_path):
    selector = claude_accounts.AccountSwitch(state_path=tmp_path / 'state.json', run_use=lambda label: {})
    with pytest.raises(claude_accounts.AccountError, match='Activate'):
        selector.use('work')


def test_generation_account_display_is_public_not_selector():
    from claude_live import host_row_fields
    row = host_row_fields({'execution_id': 'cc-example', 'role': 'Manager', 'cwd': '/fixture',
        'account': {'label': 'personal', 'epoch': 4, 'identity': 'private-hash',
                    'email': 'personal@example.test', 'config_dir': '/private/login'}})
    assert row['account'] == {'label': 'personal', 'epoch': 4, 'identity': {'email': 'personal@example.test'}}
    assert 'private' not in json.dumps(row)


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeProc:
    def __init__(self, pid=4242):
        self.pid = pid
        self.code = None

    def poll(self):
        return self.code


class Machine:
    """The mutable facts a switch reads: the CLI status, the child, the log and the clock."""

    def __init__(self, labels=('personal', 'work'), selected='personal', epoch=4):
        self.clock = Clock()
        self.labels = list(labels)
        self.selected, self.epoch = selected, epoch
        self.proc = None
        self.alive = False
        self.spawns = []
        self.reads = 0
        self.receipts = {}
        self.login = {}

    def status(self):
        """The actual shape of scripts/claude_headless/accounts.py::status()."""
        self.reads += 1
        accounts = []
        for label in self.labels:
            accounts.append({'label': label,
                             'config_dir': '/home/daniel347x/.claude-work' if label == 'work' else None,
                             'identity': 'a1b2c3d4e5f6a1b2c3d4e5f6', 'email': label + '@example.test',
                             'login_at': 1792899593.0,
                             'auth': {'loggedIn': True, 'authMethod': 'claude.ai',
                                      'subscriptionType': 'max', 'email': label + '@example.test',
                                      'accessToken': 'never-a-real-token'}})
            if label in self.login:
                accounts[-1]['login'] = self.login[label]
                accounts[-1]['auth']['loggedIn'] = self.login[label]['logged_in']
        return {'active': {'label': self.selected,
                           'config_dir': '/home/daniel347x/.claude-work' if self.selected == 'work' else None,
                           'identity': 'deadbeefdeadbeefdeadbeef', 'email': self.selected + '@example.test',
                           'login_at': 1792899593.0, 'epoch': self.epoch},
                'accounts': accounts}

    def spawn(self, record):
        self.spawns.append(record)
        self.proc = FakeProc()
        self.alive = True
        return self.proc

    def is_alive(self, pid, witness):
        return bool(pid) and bool(self.proc) and self.alive and pid == self.proc.pid

    def finish(self, code):
        self.alive = False
        if self.proc is not None:
            self.proc.code = code
        if self.spawns and code in (0, 1, 3):
            record = self.spawns[-1]
            self.receipts[record['id']] = self.receipt(record, code)

    def receipt(self, record, code=0, **changes):
        return {'schema': 'claude-restart/1', 'operation_id': record['id'],
            'request': {'account': record['account']}, 'phase': {0: 'service_ready', 1: 'recovery_required', 3: 'waiting'}[code],
            'requested_transition': {0: 'succeeded', 1: 'failed', 3: 'refused'}[code],
            'direction': 'continue_destination', 'effects': [],
            'service': {'state': {0: 'ready', 1: 'failed', 3: 'unchecked'}[code],
                        'account': {'label': self.selected, 'epoch': self.epoch}},
            'manager': {'state': 'pending'}, 'notice': {'status': 'scheduled'},
            'errors': [] if code == 0 else [{'message': 'no host signal; unsettled work retained' if code == 3 else
                                            'destination selected but replacement startup failed'}],
            'commands': {'recover': 'bash scripts/claude_restart.sh --recover ' + record['id']}, **changes}


class SwitchFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.machine = Machine()

    def tearDown(self):
        self.temp.cleanup()

    def switch(self, **fields):
        machine = self.machine
        switch = claude_accounts.AccountSwitch(
            state_path=self.machine_dir() / 'switch.json', log_path=self.machine_dir() / 'switch.log',
            run_status=fields.pop('run_status', machine.status), spawn=fields.pop('spawn', machine.spawn),
            read_operation=fields.pop('read_operation', lambda operation_id: machine.receipts.get(operation_id)),
            clock=machine.clock, alive=fields.pop('alive', machine.is_alive), **fields)
        return switch

    def machine_dir(self):
        path = self.root / 'state'
        path.mkdir(parents=True, exist_ok=True)
        return path

    def switch_call(self, switch, account, operation_id):
        answer, code = switch.switch(account, operation_id)
        return answer, code

    def attempt(self, switch, code, line=1):
        with open(switch.log_path, 'a', encoding='utf-8') as log:
            log.write(f'=== attempt {line} 12:00:0{line} exit {code}\n')


class StatusReadingTests(SwitchFixture):
    def test_canonical_status_keeps_labels_identity_and_epoch_only(self):
        reading = claude_accounts.public_status(self.machine.status())
        self.assertEqual(reading['selected'], {'label': 'personal', 'epoch': 4, 'identity': {
            'email': 'personal@example.test', 'plan': 'max', 'loggedIn': True}})
        self.assertEqual(reading['accounts'][1]['identity'],
                         {'email': 'work@example.test', 'plan': 'max', 'loggedIn': True})
        self.assertEqual([row['label'] for row in reading['accounts']], ['personal', 'work'])
        self.assertEqual([row['active'] for row in reading['accounts']], [True, False])
        self.assertNotIn('never-a-real-token', json.dumps(reading))

    def test_login_folder_paths_and_secrets_never_reach_a_browser(self):
        payload = {'selected': {'label': 'work', 'epoch': '7',
                                'identity': {'email': 'w@example.test', 'plan': 'max',
                                             'accessToken': 'secret', 'refreshToken': 'secret'}},
                   'accounts': [{'label': 'personal', 'configDir': '/home/daniel347x/.claude',
                                 'folder': '/home/daniel347x/.claude', 'enrolled': False},
                                {'label': 'work', 'config_dir': '/home/daniel347x/.claude-work'}]}
        reading = claude_accounts.public_status(payload)
        text = json.dumps(reading)
        self.assertEqual(reading['selected']['epoch'], 7)
        self.assertNotIn('/home/daniel347x', text)
        self.assertNotIn('secret', text)
        self.assertFalse(next(row for row in reading['accounts'] if row['label'] == 'personal')['enrolled'])

    def test_alias_shapes_are_tolerated(self):
        reading = claude_accounts.public_status({'current': 'work', 'labels': {'personal': {}, 'work': {}}})
        self.assertEqual(reading['selected']['label'], 'work')
        self.assertIsNone(reading['selected']['epoch'])
        self.assertEqual([row['label'] for row in reading['accounts']], ['personal', 'work'])

    def test_a_third_enrolled_label_is_a_secret_free_browser_row(self):
        self.machine.labels = ['personal', 'work', 'third']
        reading = claude_accounts.public_status(self.machine.status())
        self.assertEqual([row['label'] for row in reading['accounts']], ['personal', 'work', 'third'])
        self.assertEqual([row['active'] for row in reading['accounts']], [True, False, False])
        text = json.dumps(reading)
        self.assertNotIn('never-a-real-token', text)
        self.assertNotIn('/home/', text)
        self.assertEqual(reading['accounts'][2]['identity']['email'], 'third@example.test')

    def test_public_email_stays_on_its_own_label_when_auth_is_blank_or_identity_is_partial(self):
        self.machine.labels = ['personal', 'work', 'third', 'unknown']
        payload = self.machine.status()
        personal, work, third, unknown = payload['accounts']
        work['identity'] = {'plan': 'max', 'token': 'PRIVATE_ONLY'}
        third['auth'].update(email=None, loggedIn=False)
        unknown.pop('email')
        unknown['auth']['email'] = ''
        reading = claude_accounts.public_status(payload)
        rows = {row['label']: row for row in reading['accounts']}
        self.assertEqual(reading['selected']['identity']['email'], personal['email'])
        self.assertEqual(rows['work']['identity']['email'], work['email'])
        self.assertEqual(rows['third']['identity']['email'], third['email'])
        self.assertFalse(rows['third']['enrolled'])
        self.assertNotIn('email', rows['unknown']['identity'])
        self.assertNotIn('PRIVATE_ONLY', json.dumps(reading))

    def test_status_labels_come_from_the_cli_rows_not_a_fixed_pair(self):
        self.machine.labels = ['personal', 'work', 'third']
        self.machine.selected, self.machine.epoch = 'third', 6
        reading = self.switch().status(force=True)
        self.assertEqual(reading['labels'], ['personal', 'work', 'third'])
        self.assertEqual([row['label'] for row in reading['accounts']], ['personal', 'work', 'third'])
        self.assertEqual(reading['selected']['label'], 'third')

    def test_named_login_health_projects_dates_without_private_fields_and_needs_max_proof(self):
        payload = self.machine.status()
        personal, work = payload['accounts']
        personal['login'] = login_health('personal', 'ready', message='FAKE DIAGNOSTIC /fake/login',
                                        warning='FAKE DIAGNOSTIC', runbook_url='file:///fake/login',
                                        expires_at='2027-06-04T14:30:00+02:00')
        work['login'] = login_health('work', 'signed_out', accessToken='SYNTHETIC_NONSECRET')
        work['auth']['loggedIn'] = False
        ready, signed_out = claude_accounts.public_status(payload)['accounts']
        self.assertEqual(ready['login'], {'state': 'ready', 'verified': True,
            'window_start_at': '2027-06-01T12:30:00Z', 'expires_at': '2027-06-04T12:30:00Z',
            'runbook_url': claude_accounts.public_login(None, 'personal')['runbook_url']})
        self.assertFalse(signed_out['enrolled'])
        self.assertEqual(signed_out['login']['state'], 'signed_out')
        self.assertFalse(signed_out['login']['verified'])
        self.assertNotIn('SYNTHETIC_NONSECRET', json.dumps(signed_out))
        personal['auth']['subscriptionType'] = 'pro'
        self.assertFalse(claude_accounts.public_status(payload)['accounts'][0]['login']['verified'])
        personal['login']['label'] = 'work'
        unknown = claude_accounts.public_status(payload)['accounts'][0]['login']
        self.assertEqual(unknown['state'], 'unknown')
        self.assertIsNone(unknown['window_start_at'])

    def test_login_status_keeps_the_cached_observation_clock_and_marks_a_read_failure_unknown(self):
        self.machine.login['work'] = login_health('work')
        switch = self.switch()
        before = switch.status()
        self.machine.clock.now += 5
        cached = switch.status()
        self.assertEqual(cached['now'] - before['now'], 5)
        self.assertEqual(cached['login_observed_at'], before['login_observed_at'])
        self.assertEqual(self.machine.reads, 1)
        refreshed = switch.status(force=True)
        self.assertGreater(refreshed['login_observed_at'], cached['login_observed_at'])
        with patch.object(claude_accounts, 'account_labels', return_value=['personal', 'work']):
            switch.run_status = lambda: (_ for _ in ()).throw(OSError('FAKE DIAGNOSTIC /fake/login'))
            unknown = switch.status(force=True)
        self.assertFalse(unknown['available'])
        self.assertIsNone(unknown['login_observed_at'])
        self.assertTrue(all(row['login']['state'] == 'unknown' for row in unknown['accounts']))
        self.assertNotIn('FAKE DIAGNOSTIC', json.dumps(unknown))

    def test_annual_metadata_is_separate_and_projects_neither_bearer_nor_link(self):
        payload = self.machine.status()
        row = payload['accounts'][1]
        row['login'] = login_health('work')
        row['annual_enrollment'] = {'label': 'work', 'phase': 'stored', 'deadline': '2028-05-31T17:32:11Z',
                                    'minted_at': '2027-06-01T17:32:11Z', 'revision': '1' * 32,
                                    'authorization_url': 'stale link', 'token': 'FAKE BEARER'}
        public = claude_accounts.public_status(payload)['accounts'][1]
        self.assertEqual(public['login']['state'], 'expiring')
        self.assertEqual(public['annual_enrollment'], {'phase': 'stored', 'deadline': '2028-05-31T17:32:11Z',
                                                       'revision': '1' * 32, 'minted_at': '2027-06-01T17:32:11Z',
                                                       'warn_at': '2028-05-17T17:32:11Z'})
        for invalid in ({'minted_at': None}, {'deadline': None}, {'revision': 'invalid'},
                        {'label': 'third'}, {'phase': 'unknown'}):
            with self.subTest(invalid=invalid):
                altered = {**row, 'annual_enrollment': {**row['annual_enrollment'], **invalid,
                                                        'warn_at': '2028-05-20T17:32:11Z'}}
                reading = claude_accounts.public_status({**payload, 'accounts': [altered]})['accounts'][0]
                self.assertEqual(reading['annual_enrollment']['phase'], 'unknown')
                self.assertIsNone(reading['annual_enrollment']['warn_at'])
                self.assertEqual(reading['login'], public['login'])

    def test_unavailable_status_and_unreadable_registry_stay_unknown(self):
        switch = self.switch()
        switch.run_status = lambda: None
        with patch.object(claude_accounts, 'account_labels', side_effect=AttributeError('invalid registry shape')):
            reading = switch.status(force=True)
        self.assertFalse(reading['available'])
        self.assertEqual(reading['labels'], [])
        self.assertEqual(reading['accounts'], [])

    def test_revoked_annual_metadata_reaches_context_without_private_fields(self):
        payload = self.machine.status()
        row = payload['accounts'][1]
        row['annual_enrollment'] = {'label': 'work', 'phase': 'revoked', 'revision': '1' * 32,
            'minted_at': '2027-06-01T17:32:11Z', 'deadline': '2028-05-31T17:32:11Z',
            'token': 'FAKE BEARER', 'authorization_url': 'private native link'}
        public = claude_accounts.public_status(payload)['accounts'][1]['annual_enrollment']
        self.assertEqual(public['phase'], 'revoked')
        self.assertEqual(public['revision'], '1' * 32)
        self.assertNotIn('FAKE BEARER', json.dumps(public))
        self.assertNotIn('private native link', json.dumps(public))

    def test_a_status_that_cannot_name_the_selected_label_is_unusable(self):
        self.assertIsNone(claude_accounts.public_status({'accounts': [{'label': 'personal'}]}))
        self.assertIsNone(claude_accounts.public_status(['work']))
        self.assertIsNone(claude_accounts.public_status({}))

    def test_status_reports_an_uninstalled_command_without_running_anything(self):
        switch = self.switch(run_status=None)
        with patch.object(claude_accounts, 'STATUS_SCRIPT', self.root / 'missing.py'):
            reading = switch.status(force=True)
        self.assertFalse(reading['installed'])
        self.assertFalse(reading['available'])
        self.assertEqual(reading['status'], 'unavailable')


class Reader:
    """A facade-shaped reader: only the live Manager inventory the switch reads."""

    def __init__(self, rows):
        self.rows, self.fields = rows, None

    def sessions(self, **fields):
        self.fields = fields
        return {'sessions': self.rows}


class OperationTests(SwitchFixture):
    def test_cancel_waiting_is_durable_idempotent_and_replay_does_not_spawn(self):
        switch = self.switch()
        first = switch.switch('work', 'op-00000001')[0]['operation']
        self.assertTrue(first['canCancel'])
        cancelled = switch.cancel('op-00000001')['operation']
        self.assertEqual(cancelled['phase'], 'cancelled')
        self.assertFalse(cancelled['canCancel'])
        self.assertEqual(self.machine.selected, 'personal')
        restarted = self.switch()
        self.assertEqual(restarted.operation()['operation']['phase'], 'cancelled')
        self.assertEqual(restarted.cancel('op-00000001')['operation']['phase'], 'cancelled')
        self.assertEqual(restarted.switch('work', 'op-00000001')[0]['operation']['phase'], 'cancelled')
        self.assertEqual(len(self.machine.spawns), 1)
        # Controls unlock immediately, without waiting for the old helper's next observation.
        restarted.switch('work', 'op-00000002')
        self.assertEqual(len(self.machine.spawns), 2)
        self.assertTrue(restarted.operation()['operation']['canCancel'])

    def test_cancel_gate_survives_crash_before_operation_receipt_save(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        record = switch._read_record()
        claude_accounts.RestartControl(record['controlPath']).cancel()
        self.assertEqual(self.switch().operation()['operation']['phase'], 'cancelled')

    def test_stopping_gate_immediately_disables_cancel_before_log_or_selector_changes(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        claude_accounts.RestartControl(switch._read_record()['controlPath']).begin_stopping()
        operation = switch.operation()['operation']
        self.assertEqual(operation['phase'], 'switching')
        self.assertFalse(operation['canCancel'])
        with self.assertRaises(claude_accounts.AccountError) as caught:
            switch.cancel('op-00000001')
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'too-late'))
        self.assertEqual(self.machine.selected, 'personal')

    def test_cancel_rejects_unknown_or_malformed_id(self):
        switch = self.switch()
        for identifier, code in [('short', 400), ('op-00000009', 404)]:
            with self.assertRaises(claude_accounts.AccountError) as caught:
                switch.cancel(identifier)
            self.assertEqual(caught.exception.code, code)

    def test_missing_legacy_gate_never_grants_log_based_cancellation(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        record = switch._read_record()
        record.pop('controlPath')
        switch._save(record)
        self.assertFalse(switch.operation()['operation']['canCancel'])
        with self.assertRaises(claude_accounts.AccountError):
            switch.cancel('op-00000001')

    def test_switch_starts_the_existing_guarded_restart_and_waits(self):
        switch = self.switch()
        answer, code = self.switch_call(switch, 'work', 'op-00000001')
        operation = answer['operation']
        self.assertEqual(code, 202)
        self.assertEqual(operation['phase'], 'waiting')
        self.assertEqual(operation['account'], 'work')
        self.assertEqual(len(self.machine.spawns), 1)
        record = self.machine.spawns[0]
        self.assertEqual(record['account'], 'work')
        self.assertEqual(record['fromAccount'], 'personal')
        self.assertEqual(record['epochBefore'], 4)
        self.assertIsNone(record['managerUuid'])
        self.assertTrue(switch.state_path.is_file())
        self.assertEqual(os.stat(switch.state_path).st_mode & 0o777, 0o600)
        self.attempt(switch, 3)
        self.assertEqual(switch.operation()['operation']['phase'], 'waiting')

    def test_the_label_change_makes_it_switching_then_active(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.attempt(switch, 3)
        self.attempt(switch, 0, line=2)
        self.assertEqual(switch.operation()['operation']['phase'], 'waiting')  # log/exit alone is not service evidence
        self.machine.selected, self.machine.epoch = 'work', 5
        self.machine.finish(0)
        self.machine.clock.now += 5
        operation = switch.operation()['operation']
        self.assertEqual(operation['phase'], 'active')
        self.assertIsNotNone(operation['finishedAt'])
        # A terminal phase is written down: a later flip back does not rewrite history.
        self.machine.selected = 'personal'
        self.assertEqual(switch.operation()['operation']['phase'], 'active')

    def test_a_refusal_leaves_the_account_alone_and_says_so(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.attempt(switch, 3)
        self.machine.finish(3)
        self.machine.clock.now += 5
        operation = switch.operation()['operation']
        self.assertEqual(operation['phase'], 'refused')
        self.assertIn('no host signal', operation['detail'])
        self.assertFalse(switch.status(force=True)['selected']['label'] == 'work')

    def test_a_failure_after_the_signal_is_reported_with_its_exit(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.attempt(switch, 1)
        self.machine.finish(1)
        self.machine.clock.now += 5
        operation = switch.operation()['operation']
        self.assertEqual(operation['phase'], 'recovery_required')
        self.assertIn('replacement startup failed', operation['detail'])

    def test_a_rejected_restart_command_is_a_refusal_not_a_switch(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.attempt(switch, 2)
        self.machine.finish(2)
        self.machine.clock.now += 5
        operation = switch.operation()['operation']
        self.assertEqual(operation['phase'], 'refused')
        self.assertIn('nothing was signalled', operation['detail'])

    def test_the_same_operation_id_never_starts_a_second_restart(self):
        switch = self.switch()
        first, code = switch.switch('work', 'op-00000001')
        second, again = switch.switch('work', 'op-00000001')
        self.assertEqual((code, again), (202, 200))
        self.assertEqual(first['operation']['id'], second['operation']['id'])
        self.assertEqual(len(self.machine.spawns), 1)

    def test_a_second_id_while_one_is_running_is_refused_without_spawning(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        with self.assertRaises(claude_accounts.AccountError) as caught:
            switch.switch('personal', 'op-00000002')
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(len(self.machine.spawns), 1)

    def test_full_restart_to_same_default_still_moves_older_processes(self):
        switch = self.switch()
        body, code = switch.switch('personal', 'op-00000001')
        self.assertEqual(code, 202)
        self.assertFalse(body['operation']['alreadyActive'])
        self.assertEqual(len(self.machine.spawns), 1)

    def test_an_unenrolled_label_is_refused_before_any_process(self):
        self.machine.labels = ['personal']
        switch = self.switch()
        for label in ('work', 'third'):
            with self.assertRaises(claude_accounts.AccountError) as caught:
                switch.switch(label, 'op-00000001')
            self.assertEqual(caught.exception.code, 409)
            self.assertIn('enroll', str(caught.exception))
        self.assertEqual(self.machine.spawns, [])

    def test_a_third_enrolled_label_switches_through_the_same_guarded_operation(self):
        self.machine.labels = ['personal', 'work', 'third']
        switch = self.switch()
        answer, code = switch.switch('third', 'op-00000001')
        self.assertEqual(code, 202)
        self.assertEqual(answer['operation']['account'], 'third')
        self.assertEqual(answer['operation']['fromAccount'], 'personal')
        self.assertEqual(self.machine.spawns[0]['account'], 'third')
        self.assertEqual(switch.status(force=True)['labels'], ['personal', 'work', 'third'])

    def test_unknown_labels_and_bad_operation_ids_are_schema_errors(self):
        switch = self.switch()
        for account, identifier, code in (('work', 'short', 400), ('Root', 'op-00000001', 400),
                                          ('../root', 'op-00000001', 400), ('work', 'op 1', 400)):
            with self.subTest(account=account, identifier=identifier):
                with self.assertRaises(claude_accounts.AccountError) as caught:
                    switch.switch(account, identifier)
                self.assertEqual(caught.exception.code, code)

    def test_an_unavailable_status_refuses_the_switch(self):
        def broken():
            raise claude_accounts.AccountError(503, 'unavailable', 'not installed')
        switch = self.switch(run_status=broken)
        with self.assertRaises(claude_accounts.AccountError) as caught:
            switch.switch('work', 'op-00000001')
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(self.machine.spawns, [])

    def test_the_one_live_manager_is_resumed(self):
        reader = Reader([{'uuid': '11111111-1111-4111-8111-111111111111', 'capabilities': {'nativeInput': True}}])
        switch = self.switch(reader=reader)
        switch.switch('work', 'op-00000001')
        self.assertEqual(self.machine.spawns[0]['managerUuid'], '11111111-1111-4111-8111-111111111111')
        self.assertEqual(reader.fields, {'role': 'Manager'})

    def test_newest_registered_manager_is_resumed_even_when_halted(self):
        reader = Reader([{'uuid': '11111111-1111-4111-8111-111111111111', 'createdAt': 100,
                          'capabilities': {'nativeInput': True}},
                         {'uuid': '22222222-2222-4222-8222-222222222222', 'createdAt': 200,
                          'state': 'exited', 'capabilities': {'nativeInput': False}}])
        switch = self.switch(reader=reader)
        switch.switch('work', 'op-00000001')
        self.assertEqual(self.machine.spawns[0]['managerUuid'], '22222222-2222-4222-8222-222222222222')

    def test_selector_changed_but_failed_host_start_is_not_active(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.machine.selected, self.machine.epoch = 'work', 5
        self.machine.finish(1)
        self.machine.clock.now += 5
        self.assertEqual(switch.operation()['operation']['phase'], 'recovery_required')

    def test_selector_changed_without_success_receipt_is_not_active(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.machine.selected, self.machine.epoch = 'work', 5
        self.machine.alive = False
        self.machine.clock.now += 5
        self.assertEqual(switch.operation()['operation']['phase'], 'unknown')

    def test_old_operation_ids_remain_receipts_after_later_switches(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.machine.selected, self.machine.epoch = 'work', 5
        self.machine.finish(0)
        self.machine.clock.now += 5
        self.assertEqual(switch.operation()['operation']['phase'], 'active')
        switch.switch('personal', 'op-00000002')
        self.machine.selected, self.machine.epoch = 'personal', 6
        self.machine.finish(0)
        self.machine.clock.now += 5
        self.assertEqual(switch.operation()['operation']['phase'], 'active')
        receipt, code = switch.switch('work', 'op-00000001')
        self.assertEqual(code, 200)
        self.assertEqual(receipt['operation']['account'], 'work')
        self.assertEqual(len(self.machine.spawns), 2)
        self.assertEqual(switch.operation()['operation']['id'], 'op-00000002')
        self.assertEqual(switch.operation('op-00000001')['operation']['account'], 'work')

    def test_one_operation_id_cannot_be_rebound_to_another_account(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        with self.assertRaises(claude_accounts.AccountError) as caught:
            switch.switch('personal', 'op-00000001')
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(len(self.machine.spawns), 1)

    def test_a_pane_restart_reads_the_same_operation(self):
        switch = self.switch()
        started = switch.switch('work', 'op-00000001')[0]['operation']
        self.attempt(switch, 3)
        # A fresh module instance (the pane server restarted) sees the same durable record and no new spawn.
        restarted = self.switch()
        fresh = restarted.operation()['operation']
        self.assertEqual(fresh['id'], started['id'])
        self.assertEqual(fresh['phase'], 'waiting')
        self.assertEqual(len(self.machine.spawns), 1)

    def test_a_corrupt_record_is_ignored_not_trusted(self):
        switch = self.switch()
        switch.state_path.write_text('{not json', encoding='utf-8')
        self.assertEqual(switch.operation()['status'], 'none')
        switch.switch('work', 'op-00000001')
        self.assertEqual(switch.operation()['operation']['phase'], 'waiting')

    def test_unknown_operation_id_is_not_found(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        with self.assertRaises(claude_accounts.AccountError) as caught:
            switch.operation('op-00000009')
        self.assertEqual(caught.exception.code, 404)

    def test_recovery_receipt_survives_reload_and_never_claims_old_restore_as_target_active(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        record = switch._read_record()
        record.update(pid=None, procStart=None)  # pane died after spawn, before saving its PID
        switch._save(record)
        self.assertEqual(self.switch().operation()['operation']['phase'], 'unknown')
        self.machine.receipts[record['id']] = self.machine.receipt(record, 1, phase='starting', direction='restore_old',
            service={'state': 'starting', 'account': {'label': 'personal', 'epoch': 4}})
        self.assertEqual(self.switch().operation()['operation']['phase'], 'starting')
        self.machine.receipts[record['id']]['service']['state'] = 'ready'
        restored = self.switch().operation()['operation']
        self.assertEqual(restored['phase'], 'restored')
        self.assertIn('Switch failed; personal service restored', restored['detail'])
        self.assertIn('Manager pending', restored['detail'])
        self.assertEqual(self.switch().status(force=True)['selected']['label'], 'personal')
        second = self.switch()
        second.switch('work', 'op-00000002')
        newer = second._read_record()
        self.machine.selected, self.machine.epoch = 'work', 5
        self.machine.receipts[newer['id']] = self.machine.receipt(newer, 0, phase='starting', requested_transition='pending',
            service={'state': 'starting', 'account': {'label': 'work', 'epoch': 5}})
        self.assertEqual(self.switch().operation()['operation']['phase'], 'starting')
        self.machine.receipts[newer['id']] = self.machine.receipt(newer)
        self.assertEqual(self.switch().operation()['operation']['phase'], 'active')
        self.assertEqual(self.switch().operation(record['id'])['operation']['phase'], 'restored')
        today = self.switch().status(force=True)
        self.assertEqual(today['selected']['label'], 'work')
        self.assertEqual(today['operation']['id'], newer['id'])
        self.assertEqual(len(self.machine.spawns), 2)  # GET/reload never advances, recovers or spawns

    def test_log_attempt_lines_without_receipt_or_exit_code_stay_unknown_and_receipt_retry_reason_wins(self):
        switch = self.switch()
        switch.switch('work', 'op-00000001')
        self.attempt(switch, 3)
        with open(switch.log_path, 'a', encoding='utf-8') as log:
            log.write('prose line after attempt header\n')
        # Waiting with a receipt surfaces retry.reason from the typed claude-restart/1 receipt.
        record = switch._read_record()
        self.machine.receipts[record['id']] = self.machine.receipt(
            record, 3,
            retry={'safe_pre_stop_retry': True, 'classification': 'settlement', 'reason': 'busy seat running'},
        )
        waiting = switch.operation()['operation']
        self.assertEqual(waiting['phase'], 'waiting')
        self.assertIn('busy seat running', waiting['detail'])
        self.assertNotIn('prose line after attempt header', waiting['detail'])
        # Without a receipt or child exit code (e.g. after pane reload), log attempt lines never invent refusal.
        self.machine.receipts.clear()
        self.machine.alive = False
        reloaded = self.switch()
        self.assertEqual(reloaded.operation()['operation']['phase'], 'unknown')


class IntegrationContractTests(SwitchFixture):
    """The exact commands this pane hands the lead's scripts, pinned offline."""

    def test_the_status_command_is_the_documented_one(self):
        script = self.root / 'oc_claude_accounts.py'
        script.write_text('', encoding='utf-8')
        switch = self.switch(run_status=None)
        payload = json.dumps(self.machine.status())
        with patch.object(claude_accounts, 'STATUS_SCRIPT', script), \
                patch.object(claude_accounts.subprocess, 'run',
                             return_value=SimpleNamespace(returncode=0, stdout=payload, stderr='')) as run:
            reading = switch.status(force=True)
        self.assertTrue(reading['available'])
        self.assertEqual(run.call_args.args[0], ['bash', str(claude_accounts.SCRIPTS / 'oc.sh'),
                                                 'claude_accounts', 'status', '--json'])

    def test_the_spawn_command_is_the_existing_guarded_restart(self):
        switch = self.switch()
        record = {'id': 'switch-fixture', 'account': 'work', 'managerUuid': '11111111-1111-4111-8111-111111111111'}
        with patch.object(claude_accounts.subprocess, 'Popen') as popen:
            popen.return_value.pid = 1234
            switch._spawn(record)
        args = popen.call_args.args[0]
        self.assertEqual(args[:3], [sys.executable, '-X', 'utf8'])
        self.assertEqual(args[3], str(claude_accounts.RESTART_WRAPPER))
        self.assertEqual(args[4], '--_worker')
        self.assertEqual(args[args.index('--account') + 1], 'work')
        self.assertIn('--close-idle', args)
        self.assertEqual(args[args.index('--operation-id') + 1], 'switch-fixture')
        self.assertEqual(args[args.index('--resume') + 1], record['managerUuid'])
        self.assertTrue(popen.call_args.kwargs['start_new_session'])
        self.assertEqual(popen.call_args.kwargs['stdin'], claude_accounts.subprocess.DEVNULL)

    def test_the_restart_wrapper_passes_the_account_and_resume_through(self):
        sys.path.insert(0, str(claude_accounts.SCRIPTS))
        import oc_claude_restart
        seen = {}

        def fake_worker(script, args, timeout, interval):
            seen.update(script=script, args=args, timeout=timeout, interval=interval)
            return 0

        argv = ['oc_claude_restart.py', '--_worker', '--timeout', '3600', '--interval', '15',
                '--account', 'work', '--close-idle', '--resume', '11111111-1111-4111-8111-111111111111']
        with patch.object(oc_claude_restart, 'worker', fake_worker), patch.object(sys, 'argv', argv):
            code = oc_claude_restart.main()
        self.assertEqual(code, 0)
        self.assertEqual(seen['args'][:-2], ['--account', 'work', '--close-idle',
                                        '--resume', '11111111-1111-4111-8111-111111111111'])
        self.assertEqual(seen['args'][-2], '--operation-id')
        self.assertEqual((seen['timeout'], seen['interval']), (3600, 15))
        self.assertTrue(seen['script'].endswith('claude_restart.sh'))


@pytest.mark.parametrize('gate_phase', ['cancelled', 'stopping'])
def test_pane_projects_existing_gate_facts_even_with_canonical_row(tmp_path, monkeypatch, gate_phase):
    from claude_headless import accounts, host as host_module, restart
    from claude_headless.restart_state import read_receipt, read_operations
    from test_claude_accounts import native
    from test_claude_observer_switch import ObserverAwareHarness, invoke
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    native(home)
    native(home, home / '.claude-work', 'work@example.test')
    accounts._write(accounts.registry_path(), {'emails': {
        'personal': 'personal@example.test', 'work': 'work@example.test'}})
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: {
        **accounts._folder_identity(home / '.claude-work', accounts._read(accounts.registry_path())), 'label': label})
    h = ObserverAwareHarness(tmp_path / 'host', hold_at='prepare' if gate_phase == 'stopping' else 'inventory')
    monkeypatch.setattr(host_module, 'witness', h.witness)
    machine = Machine()
    monkeypatch.setattr(claude_accounts, '_proc_start', lambda pid: 'inert-worker-start')
    switch = claude_accounts.AccountSwitch(state_path=tmp_path / 'switch.json', log_path=tmp_path / 'switch.log',
        run_status=machine.status, spawn=machine.spawn, alive=machine.is_alive, clock=machine.clock,
        read_operation=lambda operation: read_receipt(h.state_root, operation, public=True))
    switch.switch('work', 'switch-one')
    record = switch._read_record()
    gate = claude_accounts.RestartControl(record['controlPath'])
    expected = 'cancelled' if gate_phase == 'cancelled' else 'switching'
    projections = []
    def inspect():
        before = read_operations(h.state_root)
        for reader in (switch.operation, lambda: switch.status(force=True)):
            projected = reader()['operation']
            assert projected['id'] == 'switch-one' and projected['phase'] == expected
            assert not projected['canCancel'] and projected['service']['state'] == 'unchecked'
            projections.append(projected)
        assert read_operations(h.state_root) == before and len(machine.spawns) == 1
    if gate_phase == 'stopping':
        before_effects = restart.RestartLifecycle.before_effects
        def admitted(lifecycle):
            before_effects(lifecycle)
            inspect()  # canonical pending row, stopping admission, but no host stop/effect yet
            with pytest.raises(claude_accounts.AccountError) as error:
                switch.cancel(record['id'])
            assert (error.value.code, error.value.status) == (409, 'too-late')
        monkeypatch.setattr(restart.RestartLifecycle, 'before_effects', admitted)
    try:
        with pytest.raises(restart.RestartRefused):
            invoke(h, control=gate)
        if gate_phase == 'cancelled':
            gate.cancel()  # won gate write with no pane receipt rewrite, real canonical refusal still present
            inspect()
        assert len(projections) == 2 and not h.kills and h.starts == 0
        assert 'prepare_observer_switch' in h.implemented
    finally:
        h.close()


class HttpTests(SwitchFixture):
    def setUp(self):
        super().setUp()
        self.accts = self.switch()
        self.renew_labels = []
        self.renew_inputs = []
        self.renew_closed = threading.Event()
        self.renew_fail = False
        if hasattr(claude_accounts, 'LoginRenewals'):  # Also run the wire assertions against pre-renewal bytes.
            self.accts.renewals = claude_accounts.LoginRenewals(monthly=self.fake_monthly)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_accounts = self.accts
        self.httpd.usage_readings = server.UsageReadings(
            account_reader=lambda: {'label': 'personal', 'identity': 'personal-secret', 'epoch': 4},
            run_account=lambda label: {'claude': {'ok': True, 'windows': [{'label': 'weekly', 'percent': 23}],
                                                     'account': {'label': label, 'identity': label + '-secret'}},
                                      'chatgpt': None},
            label_reader=lambda label: {'label': label, 'identity': label + '-secret'},
            run_neon=lambda: [neon_reading()],
            neon_project=lambda reading, now: {**reading, 'age_seconds': max(0.0, now - (reading.get('observed_at') or now))},
            start=lambda work: work())
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        super().tearDown()

    def fake_monthly(self, label, ask):
        self.renew_labels.append(label)
        code = ask(TEST_LINK)
        if code is None:
            self.renew_closed.set()
            raise ValueError('cancelled')
        self.renew_inputs.append(code)
        if self.renew_fail:
            raise ValueError('FAKE DIAGNOSTIC /fake/login ' + code)
        return login_health(label, 'ready', message='FAKE DIAGNOSTIC /fake/login ' + code,
                            expires_at='2027-07-04T12:30:00Z', window_start_at='2027-07-01T12:30:00Z')

    def call(self, route, *, method='GET', body=None, headers=None):
        raw = json.dumps(body).encode('utf-8') if body is not None else None
        data = None
        if raw is not None:
            data = raw
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}{route}', data=data, method=method,
                                         headers=headers or {})
        if data is not None:
            request.add_header('Content-Type', 'application/json')
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b'{}')

    def wire(self, route, *, method='GET', body=None, host, origin, login=None, site=None):
        raw = json.dumps(body).encode('utf-8') if body is not None else None
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        connection.putrequest(method, route, skip_host=True)
        connection.putheader('Host', host)
        if origin:
            connection.putheader('Origin', origin)
        if login:
            connection.putheader('Tailscale-User-Login', login)
        if site:
            connection.putheader('Sec-Fetch-Site', site)
        if raw is not None:
            connection.putheader('Content-Type', 'application/json')
            connection.putheader('Content-Length', str(len(raw)))
        connection.endheaders(raw)
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b'{}')

    def test_status_route_reports_labels_without_paths_or_secrets(self):
        self.machine.labels.append('third')
        self.machine.login['third'] = login_health('third', 'signed_out')
        code, body = self.call('/api/claude/accounts')
        self.assertEqual(code, 200)
        self.assertTrue(body['available'])
        self.assertEqual(body['selected']['label'], 'personal')
        self.assertEqual([row['label'] for row in body['accounts']], ['personal', 'work', 'third'])
        self.assertEqual(body['accounts'][2]['login']['window_start_at'], '2027-06-01T12:30:00Z')
        self.assertFalse(body['accounts'][2]['enrolled'])
        self.assertEqual(body['accounts'][2]['login']['state'], 'signed_out')
        self.assertNotIn('/home/', json.dumps(body))
        self.assertNotIn('a1b2c3d4e5f6', json.dumps(body))
        self.assertNotIn('never-a-real-token', json.dumps(body))
        self.assertIsNone(body['operation'])

    def test_monthly_renewal_submits_once_privately_without_holding_account_reads_or_selection(self):
        self.machine.labels.append('third')
        self.machine.login['third'] = login_health('third', 'signed_out')
        first_code, first = self.call(RENEW, method='POST', body=renewal_args('start'))
        self.assertEqual((first_code, first['label'], first['phase']), (200, 'third', 'awaiting_code'))
        self.assertEqual(first['authorization_url'], TEST_LINK)
        _, status = self.call('/api/claude/accounts?refresh=1')  # Human has not pasted anything.
        self.assertEqual(status['accounts'][2]['login']['state'], 'signed_out')
        self.assertEqual(self.renew_inputs, [])
        self.accts.run_use = lambda label: {'action': 'default_only', 'account': {'label': label},
                                           'running_accounts': [], 'changed': True}
        code, selected = self.call('/api/claude/account-default', method='POST',
                                   body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work'})
        self.assertEqual((code, selected['selected']['label']), (200, 'work'))
        self.assertEqual(self.call('/api/usage?account=work')[0], 200)

        paste = secrets.token_urlsafe(24) + '#' + secrets.token_urlsafe(24)
        self.assertEqual(self.call(RENEW, method='POST', body=renewal_args('paste', label='work', code=paste))[0], 409)
        code, reply = self.call(RENEW, method='POST', body=renewal_args('paste', code=paste))
        self.assertEqual((code, reply['phase'], reply['label']), (200, 'verified', 'third'))
        self.assertEqual(reply['login']['expires_at'], '2027-07-04T12:30:00Z')
        self.assertTrue(reply['login']['verified'])
        self.assertTrue(self.renew_inputs == [paste], 'the exact private code must reach the callback once')
        self.assertFalse(paste in json.dumps(reply), 'private paste escaped the callback')
        self.assertNotIn('FAKE DIAGNOSTIC', json.dumps(reply))
        self.assertNotIn('authorization_url', reply)
        self.assertEqual(self.call(RENEW, method='POST', body=renewal_args('paste', code=paste))[0], 409)
        self.assertEqual(self.renew_labels, ['third'])
        self.assertEqual(self.machine.spawns, [])
        self.assertFalse(self.accts.state_path.exists())

    def test_monthly_close_and_failed_verification_never_echo_native_output(self):
        self.call(RENEW, method='POST', body=renewal_args('start'))
        _, answer = self.call(RENEW, method='POST', body=renewal_args('close'))
        self.assertEqual(answer['phase'], 'cancelled')
        self.assertTrue(self.renew_closed.wait(2))
        self.renew_fail = True
        self.call(RENEW, method='POST', body=renewal_args('start', key='retry-test-flow'))
        paste = secrets.token_urlsafe(24) + '#' + secrets.token_urlsafe(24)
        _, answer = self.call(RENEW, method='POST', body=renewal_args('paste', key='retry-test-flow', code=paste))
        self.assertEqual(answer['phase'], 'failed')
        self.assertFalse(paste in json.dumps(answer), 'private paste was echoed on error')
        self.assertNotIn('FAKE DIAGNOSTIC', json.dumps(answer))
        self.assertNotIn('authorization_url', answer)
        self.assertNotIn('login', answer)

    def test_renewal_posts_share_existing_origin_and_json_guards(self):
        start = renewal_args('start')
        self.assertEqual(self.call(RENEW)[0], 405)
        self.assertEqual(self.call(RENEW, method='OPTIONS')[0], 403)
        self.assertEqual(self.call(RENEW + '?attempt=fixture', method='POST', body=start)[0], 403)
        self.assertEqual(self.call(RENEW, method='POST', body={**start, 'code': 'unexpected field'})[0], 400)
        self.assertEqual(self.call(RENEW, method='POST', body=start, headers={'Origin': 'https://foreign.test'})[0], 403)
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}{RENEW}', data=b'{}',
                                         headers={'Content-Type': 'text/plain'})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        self.httpd.remote_origin_policy = server.RemoteOriginPolicy(
            'https://pane.example.ts.net', 'pane.example.ts.net', 'fixture@example.test')
        allowed = {'host': 'pane.example.ts.net', 'origin': 'https://pane.example.ts.net',
                   'login': 'fixture@example.test', 'site': 'same-origin'}
        for wrong in ({'login': None}, {'login': 'foreign@example.test'}, {'site': 'cross-site'},
                      {'host': 'wrong.example.ts.net'}, {'origin': 'https://foreign.test'}):
            self.assertEqual(self.wire(RENEW, method='POST', body=start, **(allowed | wrong))[0], 403)
        self.assertEqual(self.renew_labels, [])
        self.assertEqual(self.wire(RENEW, method='POST', body=start, **allowed)[1]['phase'], 'awaiting_code')
        self.assertEqual(self.wire(RENEW, method='POST', body=renewal_args('close'), **allowed)[1]['phase'], 'cancelled')
        self.assertTrue(self.renew_closed.wait(2))

    def test_renewal_uses_the_existing_cloudflare_door_when_configured(self):
        assertion = secrets.token_hex(12)
        authority = 'pane.example.test'
        origin = 'https://' + authority

        def verify(candidate):
            if candidate != assertion:
                raise server.AccessDenied('Access did not verify this request')

        door = server.CloudflareDoor(origin, authority, SimpleNamespace(verify=verify))
        self.httpd.remote_origin_policy = server.RemoteOriginPolicy(None, None, None, door)
        headers = {'Host': authority, 'Origin': origin, 'Sec-Fetch-Site': 'same-origin'}
        start = renewal_args('start')
        self.assertEqual(self.call(RENEW, method='POST', body=start, headers=headers)[0], 403)
        headers['Cf-Access-Jwt-Assertion'] = assertion
        self.assertEqual(self.call(RENEW, method='POST', body=start,
                                   headers=headers | {'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.call(RENEW, method='POST', body=start,
                                   headers=headers | {'Host': f'127.0.0.1:{self.port}'})[0], 403)
        self.assertEqual(self.renew_labels, [])
        self.assertEqual(self.call(RENEW, method='POST', body=start, headers=headers)[1]['phase'], 'awaiting_code')
        self.assertEqual(self.call(RENEW, method='POST', body=renewal_args('close'), headers=headers)[1]['phase'],
                         'cancelled')
        self.assertTrue(self.renew_closed.wait(2))

    def test_default_route_is_separate_strict_and_never_spawns_restart(self):
        calls = []
        def use(label):
            calls.append(label)
            self.machine.selected = label
            return {'action': 'default_only', 'changed': True, 'account': {'label': label, 'epoch': 5},
                    'running_accounts': []}
        self.httpd.claude_accounts.run_use = use
        code, answer = self.call('/api/claude/account-default', method='POST',
            body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work'})
        self.assertEqual(code, 200)
        self.assertEqual(answer['selected']['label'], 'work')
        self.assertFalse(answer['restarted'])
        self.assertEqual(calls, ['work'])
        self.assertEqual(self.machine.spawns, [])
        code, _ = self.call('/api/claude/account-default', method='POST',
            body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work', 'operationId': 'unneeded'})
        self.assertEqual(code, 400)
        self.assertEqual(calls, ['work'])

    def test_switch_post_and_its_operation_read(self):
        code, body = self.call('/api/claude/account-switch', method='POST',
                               body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work',
                                     'operationId': 'op-00000001'})
        self.assertEqual(code, 202)
        self.assertEqual(body['operation']['phase'], 'waiting')
        code, body = self.call('/api/claude/account-switch?operationId=op-00000001')
        self.assertEqual(code, 200)
        self.assertEqual(body['operation']['id'], 'op-00000001')
        code, body = self.call('/api/claude/accounts')
        self.assertEqual(body['operation']['id'], 'op-00000001')
        code, body = self.call('/api/claude/account-switch?operationId=op-00000009')
        self.assertEqual(code, 404)

    def test_a_third_enrolled_label_is_a_valid_switch_target(self):
        # A syntactically valid but unenrolled label is the existing enroll refusal, never schema.
        code, body = self.call('/api/claude/account-switch', method='POST',
                               body={'schemaVersion': 1, 'backend': 'claude', 'account': 'root',
                                     'operationId': 'op-00000004'})
        self.assertEqual(code, 409)
        self.assertIn('enroll', body['error'])
        self.machine.labels = ['personal', 'work', 'third']
        code, body = self.call('/api/claude/account-switch', method='POST',
                               body={'schemaVersion': 1, 'backend': 'claude', 'account': 'third',
                                     'operationId': 'op-00000003'})
        self.assertEqual(code, 202)
        self.assertEqual(body['operation']['account'], 'third')
        self.assertEqual(self.machine.spawns[0]['account'], 'third')

    def test_a_repeated_post_is_the_same_operation(self):
        payload = {'schemaVersion': 1, 'backend': 'claude', 'account': 'work', 'operationId': 'op-00000001'}
        self.assertEqual(self.call('/api/claude/account-switch', method='POST', body=payload)[0], 202)
        self.assertEqual(self.call('/api/claude/account-switch', method='POST', body=payload)[0], 200)
        self.assertEqual(len(self.machine.spawns), 1)

    def test_named_usage_route_reads_without_switching_or_exposing_private_identity(self):
        code, body = self.call('/api/usage?account=work&refresh=1')
        self.assertEqual(code, 200)
        self.assertEqual(body['account'], 'work')
        self.assertEqual(body['claude']['account']['label'], 'work')
        self.assertNotIn('work-secret', json.dumps(body))
        self.assertNotIn('chatgpt', body)
        self.assertEqual(body['neon']['accounts'][0]['account']['active'], None)
        self.assertEqual(body['neon']['accounts'][0]['provider_data']['measurement'], 'manual')
        self.assertEqual(body['neon']['next_read_at'], 3600.0)
        self.assertNotIn('PRIVATE-NEON', json.dumps(body))
        self.assertNotIn('SECRET-NEON-TOKEN', json.dumps(body))
        self.assertEqual(self.machine.selected, 'personal')
        self.assertEqual(self.machine.spawns, [])
        for query in ('account=Root', 'account=%2E%2E%2Froot', 'account=work&account=personal', 'account=', 'refresh=0',
                      'account=work&path=x', 'refresh=1&refresh=1'):
            self.assertEqual(self.call('/api/usage?' + query)[0], 400)

    def test_usage_route_separates_deliberate_renewal_from_force_only_reads(self):
        calls = []

        class Capture:
            def snapshot(_, **kw):
                calls.append(kw)
                return {'schemaVersion': 1, 'backend': 'usage', 'called': kw}

        self.httpd.usage_readings = Capture()
        code, body = self.call('/api/usage?account=work&refresh=1&renew=1')
        self.assertEqual(code, 200)
        self.assertEqual(body['called'], {'account': 'work', 'force': True, 'renew': True})
        self.assertEqual(self.call('/api/usage?account=work&refresh=1')[0], 200)
        self.assertEqual(calls[-1], {'account': 'work', 'force': True})
        self.assertEqual(self.call('/api/usage?account=work')[0], 200)
        self.assertEqual(calls[-1], {'account': 'work', 'force': False})
        for query in ('account=work&renew=1', 'account=work&refresh=1&renew=0',
                      'refresh=1&renew=1&renew=1'):
            self.assertEqual(self.call('/api/usage?' + query)[0], 400)
        self.assertEqual(self.machine.selected, 'personal')
        self.assertEqual(self.machine.spawns, [])

    def test_a_third_label_is_read_and_cached_by_the_usage_route(self):
        self.machine.labels = ['personal', 'work', 'third']
        code, body = self.call('/api/usage?account=third&refresh=1')
        self.assertEqual(code, 200)
        self.assertEqual(body['account'], 'third')
        self.assertEqual(body['claude']['account']['label'], 'third')
        self.assertEqual(self.machine.selected, 'personal', 'a named read never selects')
        self.assertEqual(self.machine.spawns, [])
        code, body = self.call('/api/claude/accounts')
        self.assertEqual(code, 200)
        self.assertEqual([row['label'] for row in body['accounts']], ['personal', 'work', 'third'])

    def test_cancel_route_schema_origin_reload_and_too_late(self):
        self.accts.switch('work', 'op-00000001')
        route = '/api/claude/account-switch/cancel'
        args = {'schemaVersion': 1, 'backend': 'claude', 'operationId': 'op-00000001'}
        self.assertEqual(self.call(route, method='POST', body=args, headers={'Origin': 'https://evil.example'})[0], 403)
        for bad in ({**args, 'account': 'work'}, {**args, 'backend': 'claude-accounts'}, {**args, 'schemaVersion': True}):
            self.assertEqual(self.call(route, method='POST', body=bad)[0], 400)
        self.assertEqual(self.call(route)[0], 405)
        self.assertEqual(self.call(route, method='POST', body=args)[1]['operation']['phase'], 'cancelled')
        self.httpd.claude_accounts = self.switch()
        self.assertEqual(self.call('/api/claude/accounts')[1]['operation']['phase'], 'cancelled')
        self.httpd.claude_accounts.switch('work', 'op-00000002')
        record = self.httpd.claude_accounts._read_record()
        claude_accounts.RestartControl(record['controlPath']).begin_stopping()
        self.assertEqual(self.call(route, method='POST', body={**args, 'operationId': 'op-00000002'})[0], 409)

    def test_schema_and_body_guards(self):
        cases = [
            {'schemaVersion': 1, 'backend': 'claude', 'account': 'Root', 'operationId': 'op-00000001'},
            {'schemaVersion': 1, 'backend': 'claude', 'account': 'work'},
            {'schemaVersion': 1, 'backend': 'claude', 'account': 'work', 'operationId': 'op-00000001', 'path': '/x'},
            {'schemaVersion': 2, 'backend': 'claude', 'account': 'work', 'operationId': 'op-00000001'},
            {'schemaVersion': 1, 'backend': 'openai', 'account': 'work', 'operationId': 'op-00000001'},
        ]
        for body in cases:
            with self.subTest(body=body):
                code, answer = self.call('/api/claude/account-switch', method='POST', body=body)
                self.assertEqual(code, 400)
                self.assertIn('error', answer)
        self.assertEqual(self.machine.spawns, [])

    def test_a_wrong_content_type_is_refused(self):
        raw = json.dumps({'schemaVersion': 1, 'backend': 'claude', 'account': 'work',
                          'operationId': 'op-00000001'}).encode('utf-8')
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/claude/account-switch',
                                         data=raw, method='POST',
                                         headers={'Content-Type': 'text/plain'})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.machine.spawns, [])

    def test_a_cross_origin_switch_is_refused(self):
        code, body = self.call('/api/claude/account-switch', method='POST',
                               body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work',
                                     'operationId': 'op-00000001'},
                               headers={'Origin': 'https://evil.example'})
        self.assertEqual(code, 403)
        self.assertEqual(self.machine.spawns, [])

    def test_the_phone_origin_policy_reaches_the_same_routes(self):
        self.httpd.remote_origin_policy = server.RemoteOriginPolicy(
            'https://pane.example.ts.net', 'pane.example.ts.net', 'dan@example.test')
        code, body = self.wire('/api/claude/accounts', host='pane.example.ts.net',
                               origin='https://pane.example.ts.net', login='dan@example.test', site='same-origin')
        self.assertEqual(code, 200)
        self.assertEqual(body['selected']['label'], 'personal')
        code, body = self.wire('/api/claude/account-switch', method='POST',
                               body={'schemaVersion': 1, 'backend': 'claude', 'account': 'work',
                                     'operationId': 'op-00000001'},
                               host='pane.example.ts.net', origin='https://pane.example.ts.net',
                               login='dan@example.test')
        self.assertEqual(code, 202)
        self.assertEqual(body['operation']['phase'], 'waiting')
        # The same route from another identity or origin is refused.
        for headers in ({'login': 'someone@example.test'}, {'origin': 'https://elsewhere.example'},
                        {'site': 'cross-site'}):
            with self.subTest(**headers):
                code, _ = self.wire('/api/claude/accounts', host='pane.example.ts.net',
                                    origin=headers.get('origin', 'https://pane.example.ts.net'),
                                    login=headers.get('login', 'dan@example.test'), site=headers.get('site'))
                self.assertEqual(code, 403)


def test_annual_callable_through_pane_with_native_standin(annual_home, annual_provider, monkeypatch, request):
    """Real C1 API, PTY parsing and private store behind the actual pane HTTP route."""
    import oc_claude_accounts as cli

    witness = annual_provider()
    http = HttpTests()
    http.setUp()
    request.addfinalizer(http.tearDown)
    http.machine.labels.append('third')
    http.machine.login['third'] = login_health('third')
    monkeypatch.setattr(cli.accounts, 'status', http.machine.status)
    monkeypatch.setattr(cli, 'connect', lambda **_: SimpleNamespace(health={}))
    http.accts.run_status = cli.status  # Same CLI projection, but all account and host input is inert.

    def post(action, **fields):
        return http.call(RENEW, method='POST', body=renewal_args(action, mode='annual', **fields))

    code, first = post('start')
    assert (code, first['label'], first['phase']) == (200, 'third', 'awaiting_code')
    assert first['authorization_url'] == ANNUAL_TEST_LINK
    waiting_home = Path(witness.read_text())
    assert waiting_home.is_dir()
    code, waiting = http.call('/api/claude/accounts?refresh=1')
    assert code == 200 and waiting['accounts'][2]['annual_enrollment']['phase'] == 'not_enrolled'
    assert post('close')[1]['phase'] == 'cancelled'
    assert not waiting_home.exists()

    key = 'annual-native-2'
    assert post('start', key=key)[1]['phase'] == 'awaiting_code'
    paste = private_code()
    code, done = post('paste', key=key, code=paste)
    assert_private(json.dumps(done), paste)
    assert (code, done['phase'], done['label']) == (200, 'stored', 'third')
    assert 'authorization_url' not in done and 'login' not in done
    assert post('paste', key=key, code=paste)[0] == 409
    assert not Path(witness.read_text()).exists()
    code, after = http.call('/api/claude/accounts?refresh=1')
    assert_private(json.dumps(after), paste)
    assert code == 200 and after['selected']['label'] == 'personal'
    annual, monthly = after['accounts'][2]['annual_enrollment'], after['accounts'][2]['login']
    assert annual == {'phase': 'stored', 'minted_at': '2027-06-01T17:32:11Z',
                      'deadline': '2028-05-31T17:32:11Z', 'revision': done['revision'],
                      'warn_at': '2028-05-17T17:32:11Z'}
    assert done['revision'] and done['deadline'] == annual['deadline']
    assert monthly == waiting['accounts'][2]['login']
    assert (annual_home / '.claude-third' / '.credentials.json').read_text() == 'native login left alone'
    assert (annual_home / '.local/state/opencode-companion/claude-account.json').read_text() == 'selector left alone'
    assert http.renew_labels == [] and http.machine.spawns == []


class NamedUsageTests(unittest.TestCase):
    def cache(self, **fields):
        return ProviderCache(
            account_reader=lambda: {'identity': 'selected-personal', 'epoch': 4},
            label_reader=fields.pop('label_reader', lambda label: {'identity': label + '-private', 'epoch': 4}),
            **fields)

    @staticmethod
    def reading(label, percent):
        return {'claude': {'ok': True, 'account': {'label': label, 'identity': label + '-private', 'epoch': 4},
                           'windows': [{'label': 'weekly', 'percent': percent, 'resets_at': '2026-10-26T00:00:00Z'}]},
                'chatgpt': None}

    def test_both_view_caches_are_labelled_separate_and_age_independently(self):
        now, seen, jobs = [1000.0], [], []
        def named(label):
            seen.append(label)
            return self.reading(label, 10 if label == 'personal' else 85)
        cache = self.cache(run_account=named, run=lambda: self.fail('view cannot read default/GPT'),
                           start=jobs.append, clock=lambda: now[0])
        self.assertEqual(cache.snapshot(account='work')['status'], 'loading')
        self.assertEqual(seen, [])
        jobs.pop(0)()
        work = cache.snapshot(account='work')
        self.assertEqual((work['account'], work['claude']['windows'][0]['percent']), ('work', 85))
        self.assertNotIn('private', json.dumps(work))
        now[0] += 7
        cache.snapshot(account='personal')
        jobs.pop(0)()
        self.assertEqual(cache.snapshot(account='personal')['claude']['windows'][0]['percent'], 10)
        self.assertEqual(cache.snapshot(account='work')['ageSeconds'], 7)
        self.assertEqual(seen, ['work', 'personal'])

    def test_named_read_command_uses_account_flag_and_never_default_provider(self):
        cache = self.cache(start=lambda work: work())
        with patch.object(server.subprocess, 'run', return_value=SimpleNamespace(
                returncode=0, stdout=json.dumps(self.reading('work', 85)))) as run:
            self.assertEqual(cache.snapshot(account='work')['status'], 'ready')
        self.assertEqual(run.call_args.args[0], [sys.executable, str(cache.SCRIPT), '--account', 'work', '--json'])

    def test_the_named_command_accepts_a_third_label(self):
        cache = self.cache(start=lambda work: work())
        with patch.object(server.subprocess, 'run', return_value=SimpleNamespace(
                returncode=0, stdout=json.dumps(self.reading('third', 33)))) as run:
            body = cache.snapshot(account='third')
        self.assertEqual(body['account'], 'third')
        self.assertEqual(body['claude']['windows'][0]['percent'], 33)
        self.assertEqual(run.call_args.args[0],
                          [sys.executable, str(cache.SCRIPT), '--account', 'third', '--json'])

    def test_default_and_named_view_of_an_active_third_label_share_one_reading(self):
        now, jobs, seen = [1000.0], [], []

        def named(label):
            seen.append(label)
            return self.reading(label, 42)

        cache = ProviderCache(
            account_reader=lambda: {'label': 'third', 'identity': 'third-private', 'epoch': 4},
            run_account=named, run_chatgpt=lambda: {'chatgpt': {'ok': True, 'windows': []}},
            clock=lambda: now[0], start=jobs.append)
        cache.snapshot(force=True)
        self.assertEqual(len(jobs), 2, 'one active-account read plus one independent GPT read')
        jobs.pop(0)()
        jobs.pop(0)()
        default = cache.snapshot()
        self.assertEqual(default['claude']['windows'][0]['percent'], 42)
        before = len(jobs)
        named_view = cache.snapshot(account='third')
        self.assertEqual(named_view['account'], 'third')
        self.assertEqual(named_view['claude']['windows'][0]['percent'], 42)
        self.assertEqual(len(jobs), before, 'the named view of the active third login is the same cache')
        self.assertEqual(seen, ['third'])

    def test_unknown_and_failed_named_readings_never_borrow_other_account(self):
        cache = self.cache(run_account=lambda label: {'claude': {'ok': False, 'error': 'not signed in'}, 'chatgpt': None},
                           start=lambda work: work())
        body = cache.snapshot(account='work')
        self.assertFalse(body['claude']['ok'])
        self.assertEqual(body['claude']['account']['label'], 'work')
        self.assertNotIn('windows', body['claude'])
        bad = self.cache(run_account=lambda label: self.reading('personal', 99), start=lambda work: work())
        self.assertNotIn('claude', bad.snapshot(account='work'))
        self.assertIn('another account', bad.snapshot(account='work')['error'])

    def test_named_resolution_stays_off_the_foreground_read_path(self):
        jobs = []
        cache = self.cache(run_account=lambda label: self.reading(label, 12), start=jobs.append,
                           label_reader=lambda label: self.fail('must not resolve native auth before queued job'))
        self.assertEqual(cache.snapshot(account='work')['status'], 'loading')
        self.assertEqual(len(jobs), 1)

    def test_changed_named_login_clears_old_reading_and_rejects_inflight_identity(self):
        identity, now, jobs = ['work-private'], [1000.0], []
        def run(label):
            reading = self.reading(label, 85)
            identity[0] = 'renewed-work-private'
            return reading
        cache = self.cache(run_account=run, start=jobs.append, clock=lambda: now[0],
                           label_reader=lambda label: {'identity': identity[0], 'epoch': 4})
        cache.snapshot(account='work')
        jobs.pop(0)()
        self.assertNotIn('claude', cache.snapshot(account='work'))
        # A subsequent fresh reading may publish only the identity actually resolved for this label.
        def own(label):
            value = self.reading(label, 12)
            value['claude']['account']['identity'] = identity[0]
            return value
        cache.run_account = own
        now[0] += 30
        cache.snapshot(account='work')
        jobs.pop(0)()
        self.assertEqual(cache.snapshot(account='work')['claude']['windows'][0]['percent'], 12)

    def test_default_and_named_view_of_the_active_label_share_one_reading(self):
        now, jobs, seen = [1000.0], [], []

        def named(label):
            seen.append(label)
            return self.reading(label, 42)

        def gpt():
            return {'chatgpt': {'ok': True, 'windows': [{'label': 'weekly', 'percent': 10}]}}

        cache = ProviderCache(
            account_reader=lambda: {'label': 'personal', 'identity': 'personal-private', 'epoch': 4},
            run_account=named, run_chatgpt=gpt, clock=lambda: now[0], start=jobs.append)
        cache.snapshot(force=True)
        self.assertEqual(len(jobs), 2, 'one active-account read plus one independent GPT read')
        jobs.pop(0)()
        jobs.pop(0)()
        default = cache.snapshot()
        self.assertEqual((default['claude']['windows'][0]['percent'], default['chatgpt']['windows'][0]['percent']), (42, 10))
        self.assertNotIn('account', default)
        self.assertIsNone(cache.selected.reading, 'the active label is the one account cache, not a second reader')
        before = len(jobs)
        named_view = cache.snapshot(account='personal')
        self.assertEqual((named_view['account'], named_view['claude']['windows'][0]['percent']), ('personal', 42))
        self.assertEqual(len(jobs), before, 'the named view of the active label is the same cached reading')
        self.assertEqual(seen, ['personal'], 'the active account endpoint is read once, not once per view')
        self.assertEqual(named_view['ageSeconds'], default['ageSeconds'])

    def test_provider_backoff_blocks_even_a_deliberate_read_and_keeps_stale_windows(self):
        now, jobs = [1000.0], []

        def limited(label):
            return {'claude': {'ok': False, 'stale': True,
                               'windows': [{'label': 'weekly', 'percent': 77, 'resets_at': '2026-10-26T00:00:00Z'}],
                               'error': 'HTTP 429', 'note': 'Claude quota refresh is waiting for the provider\'s retry time; last reading kept.',
                               'rate_limited': True, 'retry_at': now[0] + 600,
                               'observed_at': now[0] - 400, 'age_seconds': 400,
                               'account': {'label': label, 'identity': label + '-private', 'epoch': 4}},
                    'claude_frame_line': None}

        cache = ProviderCache(
            account_reader=lambda: {'label': 'personal', 'identity': 'personal-private', 'epoch': 4},
            run_account=limited, run_chatgpt=lambda: {'chatgpt': {'ok': True, 'windows': [], 'age_seconds': 0}},
            clock=lambda: now[0], start=jobs.append)
        cache.snapshot(force=True)
        jobs.pop(0)()
        jobs.pop(0)()
        body = cache.snapshot(force=True)
        self.assertFalse(body['claude']['ok'])
        self.assertTrue(body['claude']['stale'])
        self.assertEqual(body['claude']['windows'][0]['percent'], 77, 'the last good windows stay visible')
        self.assertAlmostEqual(body['ageSeconds'], 400.0, 'the provider age rides beside the pane age')
        self.assertEqual(body['retryAt'], now[0] + 600)
        self.assertIn('retry time', body['claude']['note'])
        self.assertEqual(jobs, [], 'a known retry_at stops the script even when Dan asks for a refresh')
        now[0] += 31
        cache.snapshot(force=True)
        self.assertEqual(len(jobs), 1, 'GPT is not held back by the Claude retry gate')
        jobs.pop(0)()
        still = cache.snapshot(force=True)
        self.assertEqual(still['claude']['windows'][0]['percent'], 77)
        self.assertGreater(still['retryAt'], now[0])
        now[0] += 601
        cache.snapshot(force=True)
        self.assertEqual(len(jobs), 2, 'after the gate the due providers read again')

    def test_each_deliberate_read_asks_the_cli_for_one_provider_and_never_selects(self):
        now, jobs = [1000.0], []

        def scripted(argv, **kwargs):
            provider = argv[argv.index('--provider') + 1] if '--provider' in argv else None
            if provider == 'chatgpt':
                payload = {'chatgpt': {'ok': True, 'windows': []}}
            elif '--account' in argv:
                label = argv[argv.index('--account') + 1]
                payload = {'claude': {'ok': True, 'windows': [], 'account': {'label': label, 'identity': label + '-private'}},
                           'claude_frame_line': None}
            else:
                payload = {'claude': {'ok': True, 'windows': [], 'account': {'label': 'default', 'identity': 'x'}},
                           'claude_frame_line': None}
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr='')

        cache = ProviderCache(
            account_reader=lambda: {'label': 'default', 'identity': 'x', 'epoch': 1},
            label_reader=lambda label: {'label': label, 'identity': label + '-private', 'epoch': 1},
            chatgpt_registry_reader=lambda: None,
            chatgpt_native_reader=lambda: {'available': True, 'active': {'known': False}, 'accounts': []},
            clock=lambda: now[0], start=jobs.append)
        cache.snapshot(force=True)
        with patch.object(server.subprocess, 'run', side_effect=scripted) as run:
            jobs.pop(0)()
            jobs.pop(0)()
        self.assertEqual(sorted(c.args[0] for c in run.call_args_list),
                         sorted([[sys.executable, str(cache.SCRIPT), '--provider', 'chatgpt', '--json'],
                                  [sys.executable, str(cache.SCRIPT), '--provider', 'claude', '--refresh-only', '--json']]))
        cache.snapshot(account='work', force=True)
        with patch.object(server.subprocess, 'run', side_effect=scripted) as run:
            jobs.pop(0)()
        self.assertEqual(run.call_args.args[0],
                          [sys.executable, str(cache.SCRIPT), '--account', 'work', '--refresh-only', '--json'])

    def test_short_provider_retry_resumes_before_normal_ttl_without_another_manual_click(self):
        now, jobs = [1000.0], []
        reading = self.reading('personal', 42)
        reading['claude'].update(ok=False, stale=True, rate_limited=True, retry_at=1075,
                                 observed_at=1000, age_seconds=30)
        cache = ProviderCache(
            account_reader=lambda: {'label': 'personal', 'identity': 'personal-private', 'epoch': 4},
            run_account=lambda label: reading, clock=lambda: now[0], start=jobs.append)
        now[0] = 1030
        cache.snapshot(account='personal', force=True)
        jobs.pop(0)()
        now[0] = 1074
        cache.snapshot(account='personal')
        self.assertEqual(jobs, [])
        now[0] = 1075
        cache.snapshot(account='personal')
        self.assertEqual(len(jobs), 1, 'retry_at, not the ordinary 120s TTL, ends the wait')

    def test_the_active_label_reads_the_selector_not_a_second_named_resolution(self):
        now, jobs = [1000.0], []

        def scripted(argv, **kwargs):
            return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(
                {'claude': {'ok': True, 'windows': [], 'account': {'label': 'personal', 'identity': 'personal-private'}},
                 'claude_frame_line': None}))

        cache = ProviderCache(account_reader=lambda: {'label': 'personal', 'identity': 'personal-private', 'epoch': 4},
                                     clock=lambda: now[0], start=jobs.append)
        cache.snapshot(force=True)
        with patch.object(server.subprocess, 'run', side_effect=scripted) as run:
            jobs.pop(0)()  # the active label's one Claude cache; GPT stays queued
        self.assertEqual(run.call_args.args[0],
                          [sys.executable, str(cache.SCRIPT), '--provider', 'claude', '--refresh-only', '--json'])
        self.assertEqual(cache.snapshot(account='personal')['claude']['account'], {'label': 'personal'})

    def test_login_change_during_refresh_also_drops_an_existing_cached_reading(self):
        identity, now, jobs = ['work-private'], [1000.0], []
        cache = self.cache(run_account=lambda label: self.reading(label, 85), start=jobs.append,
                           clock=lambda: now[0], label_reader=lambda label: {'identity': identity[0], 'epoch': 4})
        cache.snapshot(account='work')
        jobs.pop(0)()
        self.assertEqual(cache.snapshot(account='work')['claude']['windows'][0]['percent'], 85)
        def changed(label):
            identity[0] = 'different-login'
            return self.reading(label, 99)
        cache.run_account = changed
        now[0] += 120
        cache.snapshot(account='work')
        jobs.pop(0)()
        self.assertNotIn('claude', cache.snapshot(account='work'))

    def test_deliberate_renewal_reaches_cli_despite_the_panes_30_second_gap(self):
        now, jobs = [1000.0], []
        selected = {'label': 'work', 'identity': 'work-private', 'epoch': 4}
        cache = ProviderCache(account_reader=lambda: selected,
                                     clock=lambda: now[0], start=jobs.append)
        expired = self.reading('work', 85)
        expired['claude'].update(ok=False, stale=True, error='expired token', local_auth_error=True,
                                 observed_at=1, age_seconds=999)
        cache.snapshot(account='work')
        with patch.object(server, '_usage_script', return_value=expired) as child:
            jobs.pop(0)()
        self.assertNotIn('--refresh', child.call_args.args)
        now[0] += 1
        # Even a just-returned failed read must not suppress Dan's native renewal request.
        cache.snapshot(account='work', force=True, renew=True)
        self.assertEqual(len(jobs), 1)
        with patch.object(server, '_usage_script', return_value=self.reading('work', 12)) as child:
            jobs.pop(0)()
        self.assertEqual(child.call_args.args, ('--account', 'work', '--refresh'))
        self.assertEqual(child.call_args.kwargs, {'timeout': server.ReadingCache.TIMEOUT + 45})
        body = cache.snapshot(account='work')
        self.assertEqual(body['claude']['windows'][0]['percent'], 12)
        self.assertTrue(body['claude']['ok'])
        self.assertIsNone(body['error'])
        self.assertEqual(selected['label'], 'work', 'renewing never selects a login')

    def test_deliberate_click_during_an_ordinary_inflight_read_is_coalesced_once(self):
        jobs = []
        cache = self.cache(start=jobs.append, label_reader=lambda label:
                           {'label': label, 'identity': label + '-private', 'epoch': 4})
        cache.snapshot(account='work')
        cache.snapshot(account='work', force=True, renew=True)
        cache.snapshot(account='work', force=True, renew=True)
        self.assertEqual(len(jobs), 1)
        with patch.object(server, '_usage_script', return_value=self.reading('work', 85)) as child:
            jobs.pop(0)()
        self.assertEqual(child.call_args.args, ('--account', 'work'))
        self.assertEqual(len(jobs), 1, 'only the explicit pending click follows the ordinary read')
        cache.snapshot(account='work', force=True, renew=True)  # join the renewal already queued
        with patch.object(server, '_usage_script', return_value=self.reading('work', 12)) as child:
            jobs.pop(0)()
        self.assertEqual(child.call_args.args, ('--account', 'work', '--refresh'))
        self.assertEqual(jobs, [])
        self.assertFalse(cache.snapshot(account='work')['refreshing'])

    def test_backoff_drops_a_pending_renewal_and_polling_never_recreates_it(self):
        now, jobs = [1000.0], []
        cache = self.cache(start=jobs.append, clock=lambda: now[0], label_reader=lambda label:
                           {'label': label, 'identity': label + '-private', 'epoch': 4})
        limited = self.reading('work', 85)
        limited['claude'].update(ok=False, stale=True, rate_limited=True, retry_at=1600)
        cache.snapshot(account='work')
        cache.snapshot(account='work', force=True, renew=True)
        with patch.object(server, '_usage_script', return_value=limited):
            jobs.pop(0)()
        self.assertEqual(jobs, [])
        cache.snapshot(account='work', force=True, renew=True)
        self.assertEqual(jobs, [], 'known provider backoff stops even a deliberate renewal')
        now[0] = 1600
        cache.snapshot(account='work')
        with patch.object(server, '_usage_script', return_value=self.reading('work', 12)) as child:
            jobs.pop(0)()
        self.assertNotIn('--refresh', child.call_args.args, 'a later automatic retry cannot spend a retained intent')

    def test_failed_native_renewal_keeps_needs_login_when_native_status_then_loses_auth(self):
        reads = []

        def account():
            reads.append(1)
            if len(reads) > 1:
                raise RuntimeError('no enrolled native Max login currently holds work')
            return {'label': 'work', 'identity': 'work-private', 'epoch': 4}

        failed = self.reading('work', 85)
        failed['claude'].update(ok=False, stale=True, needs_login=True,
                                 error='Claude account work needs login: native renewal failed')
        cache = server.AccountUsage(run=lambda: failed, account_reader=account,
                                     view_account='work', start=lambda job: job())
        body = cache.snapshot_body(force=True, renew=True)
        self.assertTrue(body['claude']['needs_login'])
        self.assertIn('work needs login', body['claude']['error'])
        self.assertEqual(body['claude']['windows'][0]['percent'], 85)
        self.assertIsNone(body['error'])

    def test_needs_login_without_cli_windows_retains_this_accounts_historical_numbers_and_age(self):
        now, reads = [1000.0], []

        def account():
            reads.append(1)
            if len(reads) > 1:
                raise RuntimeError('no enrolled native Max login currently holds work')
            return {'label': 'work', 'identity': 'work-private', 'epoch': 4}

        failed = {'claude': {'ok': False, 'needs_login': True,
                             'error': 'Claude account work needs login: no usable enrolled native login',
                             'account': {'label': 'work', 'identity': None}}}
        cache = server.AccountUsage(run=lambda: failed, account_reader=account, clock=lambda: now[0],
                                     view_account='work', start=lambda job: job())
        previous = self.reading('work', 85)['claude']
        previous.update(observed_at=600, age_seconds=400)
        cache.account_key = cache._key({'label': 'work', 'identity': 'work-private'})
        cache._publish(previous)
        now[0] += 1
        body = cache.snapshot_body(force=True, renew=True)
        self.assertTrue(body['claude']['needs_login'])
        self.assertTrue(body['claude']['stale'])
        self.assertEqual(body['claude']['windows'][0]['percent'], 85)
        self.assertEqual(body['claude']['observed_at'], 600)
        self.assertEqual(body['ageSeconds'], 401, 'a failed lookup cannot restamp old quota as current')


def test_named_annual_usage_reaches_cli_with_monthly_auth_unavailable(monkeypatch):
    selector = {'label': 'personal', 'identity': 'fixture-personal', 'epoch': 7}
    monthly = meter_accounts(monkeypatch, selector, [METER_REVISION])
    calls = []

    def cli(*args, **kwargs):
        calls.append(args)
        data = meter_wire()
        data['claude_frame_line'] = 'Compatibility text: weekly 99 percent'
        data['claude']['credential_binding']['fixture_unprojected'] = '/fixture/private/path'
        data['claude']['login']['warning'] = 'fixture-private-native-diagnostic'
        return data

    monkeypatch.setattr(server, '_usage_script', cli)
    cache = ProviderCache(clock=lambda: METER_NOW + 10, start=lambda work: work(),
                                 run_chatgpt=lambda: pytest.fail('a named view must not read GPT'))
    body = cache.snapshot(account='third', force=True)
    assert calls == [('--account', 'third', '--refresh-only')]
    assert monthly == ['third']
    assert body['claude']['account']['label'] == 'third'
    assert [(w['kind'], w['percent']) for w in body['claude']['windows']] == [('seven_day', 41), ('five_hour', 20)]
    assert body['claude']['windows'][0]['resets_at'] == METER_NOW + 86400
    assert body['observedAt'] == METER_NOW - 6 and body['ageSeconds'] == 16
    assert body['claude']['login']['state'] == 'expired' and body['claude']['needs_login']
    assert body['claude']['native_overage']['state'] == 'allowed'
    assert body['claude']['extra_usage'] is body['claude']['reset_credits'] is None
    history = body['claude']['monthly']
    assert history['status'] == 'stale' and history['windows'][0]['percent'] == 13
    assert history['observed_at'] == METER_NOW - 200 and history['age_seconds'] == 210
    assert history['extra_usage']['used_credits'] == 450 and history['extra_usage']['monthly_limit'] == 1000
    assert history['reset_credits'][0]['count'] == 1 and history['reset_credits_stale']
    assert history['reset_credits_observed_at'] == METER_NOW - 230 and history['reset_credits_age_seconds'] == 240
    assert body['claudeFrameLine'] is None and 'chatgpt' not in body
    assert selector == {'label': 'personal', 'identity': 'fixture-personal', 'epoch': 7}
    assert not any(value in json.dumps(body) for value in ('fixture-monthly-identity', 'fixture-private-native',
                                                          'Compatibility text', '/fixture/private', 'cc-fixture', 'fixture:1'))


@pytest.mark.parametrize('drift', ['binding', 'viewed label', 'source', 'no enrollment', 'not in registry'])
def test_unmatched_annual_usage_never_publishes(monkeypatch, drift):
    selector = {'label': 'personal', 'identity': 'fixture-personal', 'epoch': 7}
    meter_accounts(monkeypatch, selector, [None if drift == 'no enrollment' else METER_REVISION])
    data = meter_wire()
    if drift == 'binding':
        data['claude']['credential_binding']['revision'] = 'b' * 32
    elif drift == 'viewed label':
        data['claude']['account']['label'] = 'work'
    elif drift == 'source':
        data['claude']['source'] = 'fixture wrong meter source'
    elif drift == 'not in registry':
        monkeypatch.setattr(claude_accounts, 'account_labels', lambda: ['personal', 'work'])
    monkeypatch.setattr(server, '_usage_script', lambda *a, **kw: data)
    cache = ProviderCache(clock=lambda: METER_NOW, start=lambda work: work())
    body = cache.snapshot(account='third')
    assert 'claude' not in body and body['observedAt'] is None and body['ageSeconds'] is None


@pytest.mark.parametrize('label,count', [('personal', 3), ('work', 1), ('third', 1)])
@pytest.mark.parametrize('status', ['ok', 'stale', 'unknown'])
def test_annual_projection_keeps_banked_resets_independent_of_monthly_quota_status(label, count, status):
    raw = meter_wire()['claude']
    raw['account']['label'] = raw['credential_binding']['label'] = label
    month = raw['monthly']
    month['account']['label'] = label
    month.update(status=status, stale=status == 'stale', reset_credits_stale=False,
                 reset_credits_rate_limited=True, reset_credits_retry_at=METER_NOW + 600,
                 fixture_private_diagnostic='private monthly diagnostic')
    month['reset_credits'][0]['count'] = count
    month['reset_credits'][0]['fixture_private_field'] = 'private grant field'
    reading = server.AccountUsage._annual_projection(raw, raw['account'], raw['credential_binding'])
    server.AccountUsage._annual_now(reading, METER_NOW + 10)
    banked = reading['monthly']
    assert banked['reset_credits'][0]['count'] == count
    assert banked['reset_credits'][0]['expires_at'] == METER_NOW + 86400
    assert banked['reset_credits_observed_at'] == METER_NOW - 230
    assert banked['reset_credits_age_seconds'] == 240
    assert banked['reset_credits_stale'] is False
    assert banked['reset_credits_rate_limited'] is True
    assert banked['reset_credits_retry_at'] == METER_NOW + 600
    assert reading['reset_credits'] is None, 'banked detail never becomes a native frame measurement'
    assert 'private' not in json.dumps(reading)


@pytest.mark.parametrize('mismatch', ['source', 'label', 'identity'])
def test_annual_projection_never_borrows_another_monthly_banked_reading(mismatch):
    raw = meter_wire()['claude']
    raw['account']['identity'] = 'expected identity'
    month = raw['monthly']
    month['account']['identity'] = 'expected identity'
    if mismatch == 'source':
        month['source'] = 'another source'
    else:
        month['account'][mismatch] = 'another account'
    projected = server.AccountUsage._annual_projection(raw, raw['account'], raw['credential_binding'])['monthly']
    assert projected['reset_credits'] is None
    assert projected['reset_credits_observed_at'] is None


def test_annual_usage_revalidates_revision_during_and_after_a_read(monkeypatch):
    selector, revision = {'label': 'personal', 'identity': 'fixture-personal', 'epoch': 7}, [METER_REVISION]
    meter_accounts(monkeypatch, selector, revision)
    now, jobs, rotate = [METER_NOW], [], [True]

    def cli(*args):
        data = meter_wire()
        data['claude']['credential_binding']['revision'] = revision[0]
        if rotate[0]:
            revision[0] = 'b' * 32  # Rotation while the old read is held.
        return data

    monkeypatch.setattr(server, '_usage_script', cli)
    cache = ProviderCache(clock=lambda: now[0], start=jobs.append)
    cache.snapshot(account='third')
    jobs.pop()()
    assert 'claude' not in cache.snapshot(account='third')
    rotate[0] = False
    now[0] += 30
    cache.snapshot(account='third')
    jobs.pop()()
    assert cache.snapshot(account='third')['claude']['credential_binding']['revision'] == 'b' * 32
    revision[0] = 'c' * 32  # The next cache hit must not need a provider read to hide older evidence.
    assert 'claude' not in cache.snapshot(account='third')


def test_selected_annual_usage_does_not_replay_a_prior_selector_epoch(monkeypatch):
    selector = {'label': 'third', 'identity': 'fixture-third', 'epoch': 7}
    meter_accounts(monkeypatch, selector, [METER_REVISION])
    now, jobs, calls = [METER_NOW], [], []

    def cli(*args):
        calls.append(args)
        data = meter_wire()
        data['claude']['account'].update(epoch=selector['epoch'], identity=selector['identity'])
        if len(calls) == 1:
            selector.update(label='personal', epoch=8)
            selector.update(label='third', epoch=9)
        return data

    monkeypatch.setattr(server, '_usage_script', cli)
    cache = ProviderCache(clock=lambda: now[0], start=jobs.append,
                                 run_chatgpt=lambda: {'chatgpt': {'ok': True}})
    cache.snapshot(force=True)
    jobs.pop(0)()
    jobs.pop(0)()
    assert 'claude' not in cache.snapshot()
    assert cache.snapshot(account='third')['claude']['windows'][0]['percent'] == 41
    now[0] += 30
    cache.snapshot()
    assert len(jobs) == 1
    jobs.pop(0)()
    selected, named = cache.snapshot(), cache.snapshot(account='third')
    assert selected['claude'] == named['claude']
    assert selected['claude']['account'] == {'label': 'third', 'epoch': 9}
    assert selected['observedAt'] == named['observedAt'] == METER_NOW - 6
    assert calls == [('--provider', 'claude', '--refresh-only'), ('--provider', 'claude')]


@pytest.mark.parametrize('shape', ['aged cache', 'elapsed reset', 'missing reset', 'missing observation'])
def test_annual_usage_keeps_unknown_distinct_from_monthly_history(monkeypatch, shape):
    meter_accounts(monkeypatch, {'label': 'personal', 'epoch': 7}, [METER_REVISION])
    now, jobs, data = [METER_NOW], [], meter_wire()
    clause = data['claude']
    clause['windows'].pop()  # No restored short window, even if one was previously cached.
    if shape == 'elapsed reset':
        clause['windows'][0]['resets_at'] = METER_NOW
    elif shape == 'missing reset':
        clause['windows'][0]['resets_at'] = None
    elif shape == 'missing observation':
        clause['observed_at'] = None
        clause['native_quota']['observed_at'] = None
        clause['native_overage'].update(state='unknown', observed_at=None, isUsingOverage=True)
    monkeypatch.setattr(server, '_usage_script', lambda *a: data)
    cache = ProviderCache(clock=lambda: now[0], start=jobs.append)
    cache.snapshot(account='third')
    jobs.pop()()
    if shape == 'aged cache':
        now[0] += 114  # Exactly 120 seconds since the frame, not since it entered the pane.
    body = cache.snapshot(account='third')
    reading = body['claude']
    assert not reading['ok'] and [w['percent'] for w in reading['windows']] == [None]
    assert body['observedAt'] == clause['observed_at']
    assert reading['monthly']['windows'][0]['percent'] == 13 and reading['monthly']['status'] == 'stale'
    assert reading['monthly']['reset_credits_observed_at'] == METER_NOW - 230
    if shape in ('aged cache', 'missing observation'):
        assert reading['native_overage']['state'] == 'unknown'


def test_annual_metadata_neither_lends_a_short_window_nor_overrides_a_legacy_monthly_read(monkeypatch):
    selected, revision = {'label': 'third', 'identity': 'third-private', 'epoch': 7}, [METER_REVISION]
    meter_accounts(monkeypatch, selected, revision)
    now, payload = [METER_NOW], [NamedUsageTests.reading('third', 12)]
    payload[0]['claude']['windows'].append({'label': 'five-hour', 'percent': 29})
    monkeypatch.setattr(server, '_usage_script', lambda *a: payload[0])
    cache = ProviderCache(clock=lambda: now[0], start=lambda work: work())
    assert [w['percent'] for w in cache.snapshot(account='third')['claude']['windows']] == [12, 29]
    now[0] += 30
    payload[0] = meter_wire()
    payload[0]['claude']['windows'].pop()
    body = cache.snapshot(account='third', force=True)
    assert [w['percent'] for w in body['claude']['windows']] == [41]
    assert body['ageSeconds'] == 36


class NeonUsageTests(unittest.TestCase):
    """The App's one Neon batch: shared by every usage view, public projection, nested failure."""

    @staticmethod
    def cache(**fields):
        fields.setdefault('run', lambda: {'claude': {'ok': True, 'windows': [],
                                                     'account': {'label': 'personal', 'epoch': 4}}})
        fields.setdefault('run_chatgpt', lambda: {'chatgpt': {'ok': True, 'windows': []}})
        fields.setdefault('account_reader', lambda: {'label': 'personal', 'identity': 'personal-private', 'epoch': 4})
        fields.setdefault('run_account', lambda label: {'claude': {'ok': True, 'windows': [],
                                                                   'account': {'label': label}}})
        return server.UsageReadings(**fields)

    def test_one_shared_batch_projects_original_clocks_and_never_advances_them(self):
        now, jobs, projections = [1000.0], [], []
        declared = {'kind': 'operator_declared', 'label': 'personal', 'declared_at': 800.0, 'identity': None}
        readings = [neon_reading('manual', 'personal', attribution=declared, active=True),
                    neon_reading('pooled_estimate', 'host')]

        def project(reading, at):
            projections.append((reading['id'], at))
            state = 'historical' if reading['id'] == 'neon:personal' else 'pooled'
            return {**reading, 'age_seconds': at - reading['observed_at'],
                    'provider_data': {**reading['provider_data'], 'observation_state': state}}

        cache = self.cache(clock=lambda: now[0], start=jobs.append, run_neon=lambda: readings, neon_project=project)
        first = cache.snapshot()
        self.assertEqual((first['neon']['accounts'], first['neon']['generated_at'], first['neon']['refreshing']),
                         ([], None, True))
        while jobs:
            jobs.pop(0)()
        now[0] += 600
        neon = cache.snapshot()['neon']
        self.assertEqual(neon['generated_at'], 1000.0, 'the local batch time is not a quota observation')
        self.assertEqual(neon['next_read_at'], 3600.0)
        self.assertEqual([row['id'] for row in neon['accounts']], ['neon:personal', 'neon:host'])
        self.assertEqual([row['account']['active'] for row in neon['accounts']], [True, None])
        self.assertEqual(neon['accounts'][0]['provider_data']['attribution'], declared)
        self.assertIsNone(neon['accounts'][1]['provider_data']['attribution'])
        self.assertEqual(neon['accounts'][0]['age_seconds'], 700.0)
        self.assertEqual(neon['accounts'][0]['provider_data']['observation_state'], 'historical')
        self.assertEqual(neon['accounts'][0]['provider_data']['manual_reading']['observed_at'], 900.0)
        self.assertEqual((projections[0][0], projections[0][1]), ('neon:personal', 1600.0))
        serialized = json.dumps(neon)
        for private in ('PRIVATE-NEON', 'SECRET-NEON-TOKEN', 'registry_path'):
            self.assertNotIn(private, serialized)

    def test_a_failed_neon_read_is_nested_and_keeps_claude_and_gpt(self):
        def fail():
            raise RuntimeError('registry /home/daniel347x/.config/PRIVATE-NEON.json is unreadable')

        cache = self.cache(clock=lambda: 1000.0, start=lambda work: work(), run_neon=fail,
                           neon_project=lambda reading, at: reading)
        body = cache.snapshot()
        self.assertTrue(body['claude']['ok'])
        self.assertIn('chatgpt', body)
        self.assertIsNone(body['error'])
        self.assertEqual(body['neon']['accounts'], [])
        self.assertIn('[local path]', body['neon']['error'])
        self.assertIn('unreadable', body['neon']['error'])

    def test_named_and_combined_views_share_one_batch_and_renew_never_reaches_neon(self):
        now, jobs, reads = [1000.0], [], []

        def read():
            reads.append(now[0])
            return [neon_reading()]

        cache = self.cache(clock=lambda: now[0], start=jobs.append, run_neon=read,
                           neon_project=lambda reading, at: reading)
        named = cache.snapshot(account='work')
        combined = cache.snapshot()
        self.assertEqual((named['neon']['accounts'], combined['neon']['accounts']), ([], []))
        while jobs:
            jobs.pop(0)()
        self.assertEqual(reads, [1000.0], 'the two views started one Neon batch, not two')
        work = cache.snapshot(account='work')
        default = cache.snapshot()
        self.assertEqual(work['neon']['accounts'][0]['id'], 'neon:personal')
        self.assertEqual(default['neon']['accounts'][0]['id'], 'neon:personal')
        self.assertEqual(reads, [1000.0])
        now[0] += 10
        cache.snapshot(account='work', renew=True)
        self.assertEqual(reads, [1000.0], 'renew=1 never asks Neon for a read')

    def test_public_projection_whitelists_provenance_and_drops_nested_extras(self):
        reading = neon_reading('manual', 'personal', observed_at=900.0,
                               attribution={'kind': 'operator_declared', 'label': 'personal',
                                            'declared_at': 800.0, 'identity': 'personal@example.test',
                                            'token': 'SECRET-ATTR'})
        reading['provider_data'].update({
            'manual_reading': {
                'taken_at': 850.0, 'observed_at': 900.0, 'taken_by': 'operator', 'source_record': '[ap:X]',
                'token': 'SECRET-MANUAL',
                'windows': {'5h': {'remaining_fraction': 0.5, 'used_fraction': 0.5, 'resets_at': 7000.0,
                                    'allowance_usd': 330.0, 'token': 'SECRET-WINDOW'},
                            'weekly': {'remaining_fraction': 0.9, 'resets_at': 10000.0},
                            'evil': {'remaining_fraction': 0.1, 'resets_at': 1.0}}},
            'reset_sources': {'5h': 'Google hand reading', 'weekly': 'Google hand reading', 'evil': 'SECRET'},
            'expired_windows': ['5h', {'id': 'weekly'}, 'evil'],
            'observed_windows': [{'id': '5h', 'label': '5h', 'percent_used': 50.0, 'resets_at': 7000.0,
                                  'token': 'SECRET-OBSERVED'}],
            'extra': {'token': 'SECRET-EXTRA'},
        })
        data = server.NeonUsage.public_reading(reading)['provider_data']
        self.assertEqual(data['manual_reading'], {
            'taken_at': 850.0, 'observed_at': 900.0, 'taken_by': 'operator', 'source_record': '[ap:X]',
            'windows': {'5h': {'remaining_fraction': 0.5, 'used_fraction': 0.5, 'resets_at': 7000.0},
                        'weekly': {'remaining_fraction': 0.9, 'used_fraction': None, 'resets_at': 10000.0}}})
        self.assertEqual(data['reset_sources'], {'5h': 'Google hand reading', 'weekly': 'Google hand reading'})
        self.assertEqual(data['expired_windows'], ['5h'])
        self.assertEqual(set(data['attribution']), {'kind', 'label', 'declared_at', 'identity'})
        self.assertEqual([(w['id'], w['percent_used']) for w in data['observed_windows']], [('5h', 50.0)])
        self.assertNotIn('token', data['observed_windows'][0])
        self.assertNotIn('extra', data)
        self.assertNotIn('SECRET', json.dumps(data))

    def test_readback_reprojects_observed_windows_and_whitelists_at_the_browser_boundary(self):
        now, jobs = [1000.0], []

        def project(saved, at):
            return {**saved,
                    'windows': [{'id': 'weekly', 'label': 'weekly', 'unit': 'usd', 'percent_used': None,
                                 'resets_at': 5000.0, 'token': 'SECRET-WIN'}],
                    'provider_data': {**saved['provider_data'], 'observation_state': 'historical',
                                      'observed_windows': [{'id': 'weekly', 'label': 'weekly', 'unit': 'usd',
                                                            'percent_used': 55.0, 'resets_at': 5000.0,
                                                            'token': 'SECRET-OBS'}],
                                      'smuggled': {'token': 'SECRET-PROJECT'}}}

        cache = self.cache(clock=lambda: now[0], start=jobs.append,
                           run_neon=lambda: [neon_reading('native', 'personal')], neon_project=project)
        cache.snapshot()
        while jobs:
            jobs.pop(0)()
        neon = cache.snapshot()['neon']
        account = neon['accounts'][0]
        self.assertEqual(account['provider_data']['observed_windows'][0]['percent_used'], 55.0)
        self.assertNotIn('token', account['provider_data']['observed_windows'][0])
        self.assertNotIn('token', account['windows'][0])
        self.assertNotIn('smuggled', account['provider_data'])
        self.assertNotIn('SECRET', json.dumps(neon))


if __name__ == '__main__':
    unittest.main()
