"""Pane-side Claude account control: the core selector, the core login rows, and Unit 3's restart.

Nothing here owns account state. Which label new work runs under is the selector written by
``claude_headless.accounts.commit_selection`` (Unit 3's sole selector writer, read lazily at the press);
each enrolled login's recorded health and sign-in times are ``Room.login_watch_health()`` and
``Room.login_signins()`` (Unit 3 3l); which accounts live sessions run under is the ``sessions.login``
fact the start records; and a full restart is Unit 3's synchronous ``oc_claude_restart --account``
command with its record in the host's kept ``restart_operations``.

This module projects those answers for the browser and validates its requests. It keeps no snapshot,
no TTL, no operation file, no PID witness, no child watcher and no retry loop: every answer is read at
the request that asks for it, and a read that fails answers by name.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

from claude_reader import ReaderError

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SCRIPTS = REPO / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless.accounts import (  # noqa: E402
    enrolled_entries, read_registry, resolve_account, valid_label,
)
from engine.login import fillers as login_fillers  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.store import Store  # noqa: E402


def _positive_number(raw):
    """Fail-closed positive finite number parser matching scripts/oc_login_watch.py (None when absent/invalid)."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        return None
    return raw if type(raw) is int else val


def _read_warning_thresholds(config_path=None):
    """Read Dan's tracked advance-warning thresholds from scripts/.oc_config.json (zero fabricated defaults)."""
    path = login_fillers.DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'claude_login_warn_lead_s': None, 'claude_signin_reminder_days': None}
    if not isinstance(data, dict):
        return {'claude_login_warn_lead_s': None, 'claude_signin_reminder_days': None}
    return {
        'claude_login_warn_lead_s': _positive_number(data.get('claude_login_warn_lead_s')),
        'claude_signin_reminder_days': _positive_number(data.get('claude_signin_reminder_days')),
    }


def account_labels():
    """Enrolled Claude account labels from the one enrollment registry."""
    return [entry['label'] for entry in enrolled_entries(read_registry(allow_missing=True))]


def selected_account():
    """Current Claude new-work login selection row from Room.login_selection(), or {}."""
    room = Room.open()
    try:
        answer = room.login_selection()
    finally:
        room.store.close()
    if not isinstance(answer, dict) or answer.get('ok') is not True:
        error = answer.get('error') if isinstance(answer, dict) else None
        message = (error.get('message') if isinstance(error, dict) else None) or (
            answer.get('message') if isinstance(answer, dict) else None
        )
        raise AccountError(503, 'unavailable', f'Room.login_selection() answered: {message or "no reading"}')
    data = answer.get('data')
    return dict(data) if isinstance(data, dict) else {}

SCHEMA_VERSION = 1
BACKEND = 'claude-accounts'
REQUEST_ID = re.compile(r'[A-Za-z0-9_-]{8,64}')
LOGIN_WORDS = ('ready', 'signed_out', 'expired', 'unknown')
LOGIN_OVERALL = ('ready', 'unknown', 'not_recorded')


class AccountError(ReaderError):
    """A refused account read/switch, with the HTTP code the pane route answers."""


def _public_identity(value):
    """The identity fields a browser may see: who is signed in (address and plan), never a token or folder path."""
    if isinstance(value, str):
        # An opaque hash is not an identity to show; only an address-like string is.
        return {'email': value[:200]} if '@' in value[:200] else {}
    if not isinstance(value, dict):
        return {}
    out = {}
    for key in ('email', 'account'):
        if isinstance(value.get(key), str) and 0 < len(value[key]) <= 200 and '@' in value[key][:200]:
            out['email'] = value[key]
            break
    for key in ('plan', 'subscriptionType', 'subscription_type', 'planType'):
        if isinstance(value.get(key), str) and 0 < len(value[key]) <= 64:
            out['plan'] = value[key]
            break
    if isinstance(value.get('loggedIn'), bool):
        out['loggedIn'] = value['loggedIn']
    return out


def _label(value):
    return value if valid_label(value) else None


def _label_of(item):
    if isinstance(item, str):
        return _label(item)
    if not isinstance(item, dict):
        return None
    for key in ('label', 'name', 'account'):
        found = _label(item.get(key))
        if found:
            return found
    return None


def _epoch_of(value):
    if type(value) is int and 0 <= value <= 2 ** 53 - 1:
        return value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,16}', value):
        return int(value)
    return None


def _login_projection(label, overall, health_rows, signins):
    """One label's core login row, read from Room's two answers; the owner's recorded fields pass verbatim.

    ``login_watch_health``'s registry status decides what an absent row means: ``not_recorded`` before the
    watcher's first run (nothing is known), ``unknown`` when the registry could not be read (rows were cleared,
    so no stale ``ready`` shows), and ``ready`` with a fresh per-login row for each enrolled label.
    """
    signed_in_at = signins.get(label)
    if overall == 'not_recorded':
        return {'status': 'not_recorded', 'checked_at': None, 'login_expires_at': None,
                'detail': None, 'signed_in_at': signed_in_at}
    row = health_rows.get(label)
    if not isinstance(row, dict):
        return {'status': 'unknown', 'checked_at': None, 'login_expires_at': None,
                'detail': None, 'signed_in_at': signed_in_at}
    status = row.get('status') if row.get('status') in LOGIN_WORDS else 'unknown'
    detail = row.get('detail')
    return {'status': status, 'checked_at': row.get('checked_at'),
            'login_expires_at': row.get('login_expires_at'),
            'detail': detail[:300] if isinstance(detail, str) else None,
            'signed_in_at': signed_in_at}


# @beacon[
#   id=opc-pane@public_status,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Project the core selector, each enrolled label's public identity and recorded login row, and Dan's optional positive-number warning thresholds (claude_login_warn_lead_s, claude_signin_reminder_days; None when absent/invalid) for the browser: addresses and plans only, never a folder path, token or native diagnostic; the login row is Room.login_watch_health's 4-state status, checked_at, raw login_expires_at and detail plus Room.login_signins' signed_in_at, with the registry's own not_recorded/unknown deciding absent rows.,
# ]
def public_status(payload):
    """Project per-label identity and login facts beside the selector, without private fields."""
    if not isinstance(payload, dict):
        return None
    selected = payload.get('selected') or {}
    if isinstance(selected, str):
        selected = {'label': selected}
    if not isinstance(selected, dict):
        selected = {}
    health = payload.get('logins') if isinstance(payload.get('logins'), dict) else {}
    raw_overall = health.get('enrollment_status') if 'enrollment_status' in health else health.get('status')
    overall = raw_overall if raw_overall in LOGIN_OVERALL else 'unknown'
    health_rows = {}
    for row in health.get('accounts') or []:
        if isinstance(row, dict) and _label(row.get('label')) is not None:
            health_rows[row['label']] = row
    signins = {}
    signins_payload = payload.get('signins') if isinstance(payload.get('signins'), dict) else {}
    signin_items = signins_payload.get('items') if 'items' in signins_payload else signins_payload.get('signins')
    for row in signin_items or []:
        if isinstance(row, dict) and _label(row.get('label')) is not None:
            signins[row['label']] = row.get('signed_in_at')
    source = payload.get('accounts') or []
    accounts = []
    for item in source:
        label = _label_of(item)
        if label is None or any(row['label'] == label for row in accounts):
            continue
        fields = item if isinstance(item, dict) else {}
        auth = fields.get('auth') if isinstance(fields.get('auth'), dict) else {}
        identity = _public_identity(fields.get('identity'))
        email = fields.get('email')
        if isinstance(email, str) and '@' in email and 'email' not in identity:
            identity['email'] = email[:200]
        plan = auth.get('subscriptionType')
        if isinstance(plan, str) and 'plan' not in identity:
            identity['plan'] = plan[:64]
        if isinstance(auth.get('loggedIn'), bool) and 'loggedIn' not in identity:
            identity['loggedIn'] = auth['loggedIn']
        accounts.append({'label': label, 'enrolled': True, 'identity': identity, 'active': False,
                         'login': _login_projection(label, overall, health_rows, signins)})
    selected_label = _label_of(selected)
    if selected_label is None:
        return None
    if selected_label not in {row['label'] for row in accounts}:
        # The selector names a label the registry did not list: report it, never hide it.
        email = selected.get('email')
        identity = _public_identity(selected.get('identity'))
        if isinstance(email, str) and '@' in email and 'email' not in identity:
            identity['email'] = email[:200]
        accounts.append({'label': selected_label, 'enrolled': True, 'identity': identity, 'active': True,
                         'login': _login_projection(selected_label, overall, health_rows, signins)})
    for row in accounts:
        row['active'] = row['label'] == selected_label
    email = selected.get('email')
    matching = next((row for row in accounts if row['label'] == selected_label), None)
    if matching is not None and isinstance(email, str) and '@' in email and 'email' not in matching['identity']:
        # The selected folder's own recorded address is the selector's own fact; other labels carry none.
        matching['identity']['email'] = email[:200]
    epoch = _epoch_of(selected.get('epoch'))
    if epoch is None:
        epoch = _epoch_of(selected.get('version'))
    if epoch is None:
        epoch = _epoch_of(payload.get('epoch'))
    if epoch is None:
        epoch = _epoch_of(payload.get('version'))
    identity = _public_identity(selected.get('identity')) or _public_identity(selected)
    if matching and matching['identity']:
        identity = {**matching['identity'], **identity}   # the folder's plan fills in for the selector's email
    selected_public = {'label': selected_label, 'epoch': epoch, 'identity': identity,
                       'signed_in_at': matching['login']['signed_in_at'] if matching else None}
    out = {'selected': selected_public, 'default_for_new_work': selected_public, 'accounts': accounts,
           'login_overall': overall}
    if 'claude_login_warn_lead_s' in payload:
        out['claude_login_warn_lead_s'] = _positive_number(payload.get('claude_login_warn_lead_s'))
    if 'claude_signin_reminder_days' in payload:
        out['claude_signin_reminder_days'] = _positive_number(payload.get('claude_signin_reminder_days'))
    return out


def _room_result(room, name):
    """One named Room read's data, or an AccountError naming what could not answer."""
    reader = getattr(room, name, None)
    if not callable(reader):
        raise AccountError(503, 'unavailable',
                           f'Room.{name}() is not available in this checkout (Unit 3 3l is not built); '
                           'the login rows are not known')
    answer = reader()
    if not isinstance(answer, dict) or answer.get('ok') is not True:
        message = (answer or {}).get('message') if isinstance(answer, dict) else None
        raise AccountError(503, 'unavailable', f'Room.{name}() answered: {message or "no reading"}')
    data = answer.get('data')
    if not isinstance(data, dict):
        raise AccountError(503, 'unavailable', f'Room.{name}() answered without its documented data')
    return data


def _core_status():
    """The selector and every enrolled label, read from the core's own selector and registry.

    Deliberately no identity probe and no login-health read here: the design's account model exposes the
    label (the folder's address is not a first-class App fact), and ``Room.login_watch_health`` alone owns
    each login's health, so this read never becomes a second login reader.
    """
    return {'selected': selected_account(), 'accounts': [{'label': label} for label in account_labels()]}


def _commit_default(label):
    """Choose the new-work default through Unit 3's sole F1 selector writer (`commit_selection`).

    Reads the current `login_selection` row once to obtain `expected_version` and report `changed`
    truthfully, then invokes `claude_headless.accounts.commit_selection` inside `Store.write('login')`.
    Both selection checks explicitly accept lapse with enrolled scope; the returned account carries access.
    """
    from claude_headless import accounts as core
    commit = getattr(core, 'commit_selection', None)
    if not callable(commit):
        raise AccountError(503, 'unavailable',
                           'claude_headless.accounts.commit_selection is not available in this checkout '
                           '(Unit 3 expected); the new-work default was not changed')
    account = resolve_account(label, accept_lapsed=True)
    current = selected_account()
    compare_keys = tuple(k for k in ('label', 'config_dir', 'identity', 'scope') if k in account)
    if current and all(current.get(key) == account.get(key) for key in compare_keys):
        return {'changed': False, 'account': {**current, 'access': account.get('access')}}
    raw_version = current.get('version') if isinstance(current, dict) else None
    if raw_version is None and isinstance(current, dict):
        raw_version = current.get('epoch')
    expected_version = int(raw_version) if type(raw_version) is int and raw_version >= 0 else 0
    store = Store.open()
    try:
        committed = commit(account, expected_version, store=store, accept_lapsed=True)
    except StateRefused as error:
        raise AccountError(409, error.code, str(error)) from None
    finally:
        store.close()
    saved = committed.get('selection') if isinstance(committed, dict) and isinstance(committed.get('selection'), dict) else committed
    changed = bool(committed.get('changed', True)) if isinstance(committed, dict) else True
    return {'changed': changed, 'account': {**saved, 'access': committed.get('access')}}


class AccountSwitch:
    """Account reads, the new-work default, and Unit 3's full restart; every answer is read at the request."""

    def __init__(self, *, core_status=None, room=None, use_selection=None, run_restart=None, clock=None,
                 config_path=None):
        self.core_status = core_status or _core_status
        self.room = room or Room.open
        self.use_selection = use_selection or _commit_default
        self.run_restart = run_restart or self._run_restart
        self.clock = clock or time.time
        self.config_path = config_path

    def status(self):
        """The selector and every enrolled label, read from the core now."""
        core = self.core_status()
        try:
            room = self.room()
            try:
                health = _room_result(room, 'login_watch_health')
                signins = _room_result(room, 'login_signins')
                running = self._running_accounts(room)
            finally:
                room.store.close()
        except AccountError:
            raise
        except Exception as error:  # noqa: BLE001 - an unreadable core is answered by name at the route
            raise AccountError(503, 'unavailable',
                               f'the account rows could not be read: {type(error).__name__}: {error}') from None
        thresholds = _read_warning_thresholds(self.config_path)
        body = public_status({'selected': core.get('selected'), 'accounts': core.get('accounts'),
                              'logins': health, 'signins': signins, **thresholds})
        if body is None:
            raise AccountError(503, 'unavailable', 'the Claude account selector named no account')
        return {'schemaVersion': SCHEMA_VERSION, 'backend': BACKEND, 'status': 'ready', 'available': True,
                'now': self.clock(), **body,
                'running_accounts': running['accounts'], 'running_accounts_available': running['complete'],
                'running_accounts_unrecorded': running['unrecorded']}

    def _running_accounts(self, room):
        """Claude/Neon running sessions grouped by the login each start recorded, read per supported engine."""
        counts, unrecorded = {}, 0
        for engine in ('claude', 'antigravity'):
            answer = room.running_sessions(engine=engine)
            if not isinstance(answer, dict) or answer.get('ok') is not True:
                message = (answer or {}).get('message') if isinstance(answer, dict) else None
                raise AccountError(503, 'unavailable',
                                   f'Room.running_sessions(engine={engine!r}) answered: {message or "no reading"}')
            for item in answer.get('items') or []:
                if not isinstance(item, dict) or item.get('engine') != engine:
                    continue
                label = item.get('login')
                if isinstance(label, str) and valid_label(label):
                    counts[label] = counts.get(label, 0) + 1
                else:
                    unrecorded += 1
        return {'accounts': [{'label': label, 'count': counts[label]} for label in sorted(counts)],
                'complete': unrecorded == 0, 'unrecorded': unrecorded}

    # @beacon[
    #   id=opc-pane@AccountSwitch.use,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One default-only selection through Unit 3's sole F1 selector writer (claude_headless.accounts.commit_selection via Store.write('login')), passing expected_version from Room.login_selection() with no actor column; running generations keep their login and no restart is requested.,
    # ]
    def use(self, label):
        """Choose the new-work default through the one core act; no restart follows."""
        if not valid_label(label):
            raise AccountError(400, 'schema', 'the account label must be a short lowercase name')
        try:
            result = self.use_selection(label)
        except StateRefused as error:
            raise AccountError(409, error.code, str(error)) from None
        except ValueError as error:
            raise AccountError(409, 'conflict', str(error)) from None
        except RuntimeError as error:
            raise AccountError(503, 'unavailable', str(error)) from None
        account = result.get('account') if isinstance(result, dict) else None
        if not isinstance(account, dict) or _label(account.get('label')) is None:
            raise AccountError(503, 'unavailable', 'the selection answered without its chosen account')
        identity = _public_identity(account.get('identity')) or _public_identity(account)
        epoch = _epoch_of(account.get('epoch'))
        if epoch is None:
            epoch = _epoch_of(account.get('version'))
        selected_public = {'label': account['label'], 'epoch': epoch,
                           'identity': identity}
        return {'schemaVersion': SCHEMA_VERSION, 'backend': BACKEND, 'status': 'ready', 'available': True,
                'selected': selected_public, 'default_for_new_work': selected_public,
                'action': 'default_only', 'changed': bool(result.get('changed')),
                'restarted': False}

    # @beacon[
    #   id=opc-pane@AccountSwitch.switch,
    #   slice_labels=opc-pane,opc-manager,opc-provider-billing,opc-claude-restart,
    #   kind=ast,
    #   comment=Start Unit 3's one synchronous full-restart press (oc.sh claude_restart --account LABEL --operation-id ID, optional --expected-active CAS) and answer the host's kept restart_operations row for that id; a command that refuses before any operation records nothing and its own exit and words are answered by name. No App operation file, PID witness, watcher or retry exists.,
    # ]
    def switch(self, account, operation_id, expected_active=None):
        if not valid_label(account):
            raise AccountError(400, 'schema', 'the account label must be a short lowercase name')
        if not isinstance(operation_id, str) or not REQUEST_ID.fullmatch(operation_id):
            raise AccountError(400, 'schema', 'operationId must be 8-64 letters, digits, _ or -')
        if expected_active is not None and not valid_label(expected_active):
            raise AccountError(400, 'schema', 'expectedActive must be an account label or null')
        completed = self.run_restart(account, operation_id, expected_active)
        record = self.operation_record(operation_id)
        detail = ' '.join(((completed.stderr or '') or (completed.stdout or '')).split())[-400:]
        if record is None and completed.returncode != 0:
            raise AccountError(502, 'refused',
                               f'the claude_restart command refused the switch (exit {completed.returncode})'
                               + (f': {detail}' if detail else ''))
        return {'schemaVersion': SCHEMA_VERSION, 'backend': BACKEND,
                'operation': record or {'id': operation_id, 'phase': 'not known'},
                'exitCode': completed.returncode, 'detail': detail or None}, 200

    def _run_restart(self, account, operation_id, expected_active):
        """Run the owner's own synchronous command, passing only its account, id and optional CAS label."""
        argv = ['bash', str(SCRIPTS / 'oc.sh'), 'claude_restart', '--account', account,
                '--operation-id', operation_id]
        if expected_active is not None:
            argv += ['--expected-active', expected_active]
        try:
            return subprocess.run(argv, cwd=str(REPO), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, encoding='utf-8', errors='replace')
        except OSError as error:
            raise AccountError(503, 'unavailable',
                               f'the claude_restart command could not run: {type(error).__name__}: {error}') from None

    def operation_record(self, operation_id):
        """The host's kept restart_operations row for this id, projected; None when no row exists."""
        from claude_headless.host import STATE_ROOT
        import claude_headless.restart_record as restart_record
        try:
            row = restart_record.read_operations(STATE_ROOT, operation_id)
        except Exception as error:  # noqa: BLE001 - an unreadable record is answered by name at the route
            raise AccountError(503, 'unavailable',
                               f'the restart_operations record could not be read: {type(error).__name__}: {error}') from None
        return _public_operation(row) if isinstance(row, dict) else None

    def operation(self, operation_id=None):
        """One operation id, or the newest recorded operation, read from the host's own record."""
        if operation_id is None:
            from claude_headless.host import STATE_ROOT
            import claude_headless.restart_record as restart_record
            try:
                rows = restart_record.read_operations(STATE_ROOT, limit=1)
            except Exception as error:  # noqa: BLE001 - an unreadable record is answered by name at the route
                raise AccountError(503, 'unavailable',
                                   f'the restart_operations record could not be read: {type(error).__name__}: {error}') from None
            record = _public_operation(rows[0]) if rows else None
        else:
            if not isinstance(operation_id, str) or not REQUEST_ID.fullmatch(operation_id):
                raise AccountError(400, 'schema', 'operationId must be 8-64 letters, digits, _ or -')
            record = self.operation_record(operation_id)
        return {'schemaVersion': SCHEMA_VERSION, 'backend': BACKEND,
                'status': 'operation' if record else 'none', 'operation': record}


def _public_operation(row):
    """The host's restart_operations row as the page shows it: its own phase and recorded words, nothing derived."""
    error = row.get('error')
    return {'id': row.get('operation_id'), 'phase': row.get('phase'), 'kind': row.get('kind'),
            'account': row.get('account_target'), 'oldHostDrained': row.get('old_host_drained'),
            'createdAt': row.get('created_at'), 'updatedAt': row.get('updated_at'),
            'error': error[:400] if isinstance(error, str) else None}
