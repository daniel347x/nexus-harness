"""Native Claude login folders; secret-free selection, shared stores, no token swapping.

An explicit default-only action or guarded restart commits selection. The default is deliberately
CLAUDE_CONFIG_DIR *unset*, not ~/.claude (native .claude.json moves when set).
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time

# These contain authentication/account policy, identifiers, or account-bound caches.
# `.oauth_refresh.lock` is the CLI's lock directory guarding one folder's own token refresh
# (its .credentials.json): per-login state, often left behind empty, never a shared store.
# Backup artifacts stay local too: they are snapshots, not active shared stores.
# The safety net's tripwire sentinel (oc_tripwire.SENTINEL_NAME) is one file per folder,
# watched where it lies: never linked, moved or replaced.
# All other existing children are shared, including future user-authored stores.
PRIVATE = {'.credentials.json', '.claude.json', 'backups', 'cache', 'telemetry',
           'statsig', 'remote-settings.json', 'policy-limits.json',
           'policy-limits.json.stamp.json', '.oauth_refresh.lock', '.oauth_refresh.lock.owner',
           'OC-SENTINEL-DO-NOT-DELETE'}
RELINKABLE = {'.last-cleanup', '.last-update-result.json'}  # disposable installation housekeeping
PROJECT_KEYS = {'allowedTools', 'hasTrustDialogAccepted', 'mcpServers', 'mcpContextUris',
                'enabledMcpjsonServers', 'disabledMcpjsonServers',
                'hasClaudeMdExternalIncludesApproved', 'hasClaudeMdExternalIncludesWarningShown'}
PREFERENCE_KEYS = {'hasCompletedOnboarding', 'lastOnboardingVersion', 'installMethod',
                   'autoUpdates', 'autoUpdatesProtectedForNative', 'theme', 'verbose',
                   'preferredNotifChannel', 'mcpServers'}
LOGIN_RUNBOOK = 'https://workflowy.com/#/a1b2c3d4e5f6'  # [ap:MKM0TW]
SIGN_IN_WINDOW = timedelta(days=3)    # Claude 2.1.325 text gives this window, JSON gives its upper bound.
LOGIN_LEAD = timedelta(days=3)  # Warning lead, separate from the eligibility cutoff.
STORED_OAUTH = 'stored_oauth'
ANNUAL_OAUTH = 'annual_oauth'
ANNUAL_AUTH_FAILED = 'annual_authentication_failed'
EXPIRY_BASES = {STORED_OAUTH: ('native_time_limit', 'login_ended_time_limit', 'credential_cleared'),
                ANNUAL_OAUTH: ('annual_credential_expired', ANNUAL_AUTH_FAILED)}


def registry_path():
    return Path.home() / '.config/opencode-companion/claude-accounts.json'


def selector_path():
    return Path.home() / '.local/state/opencode-companion/claude-account.json'


def valid_label(value):
    """Account names are nonempty lowercase letters, digits and hyphens, never paths."""
    return isinstance(value, str) and re.fullmatch(r'[a-z0-9-]+', value) is not None


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {} if default is None else default


def _write(path, data):
    """Private atomic replacement, with file AND directory durability and exact readback.

    A raised error after replace is deliberately not a claim that the old value remains.
    The transition driver reconciles the persisted selector even when this function raises.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_parent(path)
        if _read(path) != data:
            raise OSError('atomic account record readback differs from the intended value')
    finally:
        temporary.unlink(missing_ok=True)


def _sync_parent(path):
    fd = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def selector_snapshot():
    """Exact selector presence/value and independently resolved native folder identity.

    Missing is meaningful only as a recorded old input; malformed/unreadable is an error,
    never an implicit default or old-account recovery decision.
    """
    try:
        value = json.loads(selector_path().read_text(encoding='utf-8'))
        present = True
    except FileNotFoundError:
        value, present = {}, False
    if (not isinstance(value, dict) or type(value.get('epoch', 0)) is not int
            or value.get('epoch', 0) < 0 or not isinstance(value.get('config_dir'), (str, type(None)))):
        raise ValueError('malformed Claude account selector')
    account = _folder_identity(value.get('config_dir'), _read(registry_path()))
    return {'present': present, 'value': value,
            'account': {**{k: account.get(k) for k in ('label', 'config_dir', 'identity')},
                        'epoch': value.get('epoch', 0)}}


def same_account(left, right):
    return all(left.get(k) == right.get(k) for k in ('config_dir', 'identity', 'epoch'))


def selection_truth(old, destination, operation_id, target_epoch):
    """Classify actual persisted/native truth, never the writer's exception position."""
    actual = selector_snapshot()
    if (actual['present'] == old['present'] and actual['value'] == old['value']
            and same_account(actual['account'], old['account'])):
        return 'old', actual
    value = actual['value']
    if (destination is not None and actual['present'] and value.get('operation_id') == operation_id
            and value.get('epoch') == target_epoch
            and all(value.get(k) == destination.get(k) for k in ('label', 'config_dir', 'identity'))
            and same_account(actual['account'], {**destination, 'epoch': target_epoch})):
        return 'destination', actual
    return 'other', actual


def credentials_path(account=None):
    account = selected_account() if account is None else account
    return Path(account.get('config_dir') or (Path.home() / '.claude')) / '.credentials.json'


def account_environment(env, account):
    """Apply the deliberate selection only AFTER launch sanitization."""
    env = dict(env)
    env.pop('CLAUDE_CONFIG_DIR', None)
    if account.get('config_dir'):
        env['CLAUDE_CONFIG_DIR'] = str(account['config_dir'])
    return env


def _folder_identity(config_dir, registry):
    state = Path(config_dir) / '.claude.json' if config_dir else Path.home() / '.claude.json'
    native = _read(state).get('oauthAccount') or {}
    email = str(native.get('emailAddress') or '').casefold()
    key = native.get('accountUuid') or email
    credential = Path(config_dir or Path.home() / '.claude') / '.credentials.json'
    try:
        login_at = credential.stat().st_mtime
    except FileNotFoundError:
        login_at = 0
    # No token or token hash enters records. Unknown native identity stays folder-specific.
    identity = hashlib.sha256(str(key or ('folder:' + str(credential.parent))).encode()).hexdigest()[:24]
    label = next((label for label, expected in registry.get('emails', {}).items()
                  if email and email == expected.casefold()), 'default' if config_dir is None else 'unmapped')
    return {'label': label, 'config_dir': str(config_dir) if config_dir else None,
            'identity': identity, 'email': email or None, 'login_at': login_at}


def _launch_folder_identity(directory, registry, retained):
    """Resolve routing from native local metadata, or an already authorized folder with no native email."""
    try:
        row = _folder_identity(directory, registry)
    except (OSError, ValueError, TypeError, AttributeError):
        # Missing/unreadable identity isn't a different native identity. Never infer
        # the canonical account from other labels or follow an unregistered path.
        row = {'label': 'default' if directory is None else 'unmapped', 'config_dir': directory,
               'identity': None, 'email': None, 'login_at': 0}
    if row['email'] or (directory is not None and directory not in registry.get('directories', ())):
        return row
    labels = registry.get('emails', {})
    label = retained.get('label')
    if retained.get('config_dir') == directory and label in labels:
        return {**row, 'label': label, 'identity': retained.get('identity') or row['identity']}
    if directory is not None:
        label = next((name for name in labels if valid_label(name)
                      and Path(directory) == Path.home() / ('.claude-' + name)), None)
        if label:
            return {**row, 'label': label}
    return row


# @beacon[
#   id=opc@claude_account_labels,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The enrolled label vocabulary comes from the existing email registry plus the default login's actual email mapping; an unlabelled default stays default rather than being guessed from another label.,
# ]
def account_labels(registry=None):
    """Registry labels plus the native default login, without changing either record."""
    registry = _read(registry_path()) if registry is None else registry
    default = _folder_identity(None, registry)['label']
    return list(dict.fromkeys([default, *registry.get('emails', {})]))


# @beacon[
#   id=opc@selected_claude_account,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Read the secret-free selector. Ordinary callers use native folder identity; launch can retain an authorized label when monthly metadata is absent. An unset config directory still means the canonical native folder.,
# ]
def selected_account(*, for_launch=False):
    registry, selector = _read(registry_path()), _read(selector_path())
    directory = selector.get('config_dir')
    account = (_launch_folder_identity(directory, registry, selector) if for_launch
               else _folder_identity(directory, registry))
    return {**account, 'epoch': selector.get('epoch', 0)}


def max_plan(name):
    """auth status / initialize subscriptionType names an enrolled Max/Ultra plan, via the shared provider table."""
    from allocator_providers import is_claude_max_plan
    return is_claude_max_plan(name)


def is_api_key_auth(auth):
    """Whether auth status facts carry an API key (API billing), via the shared provider table."""
    from allocator_providers import is_claude_api_key_auth
    return is_claude_api_key_auth(auth)


def _expiry(value, *, millis=False):
    try:
        if millis and type(value) in (int, float) and value > 0:
            return datetime.fromtimestamp(value / 1000, timezone.utc)
        if isinstance(value, str):
            date = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if date.tzinfo is not None:
                return date.astimezone(timezone.utc) if date.year > 1 else None
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _iso(date):
    return date.isoformat().replace('+00:00', 'Z') if date is not None else None


# @beacon[
#   id=opc@claude_observe_login,
#   slice_labels=opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Observe the exact folder identity and refresh grant end without exporting tokens or hashing them. A precise grant end survives access refresh; without it only the unchanged file version binds. Missing and torn reads prove nothing; the annual lane has a separate revision owner.,
# ]
def observe_login(account, mode):
    """Return (binding, expiry basis, grant end) without retaining the native credential document."""
    if mode != STORED_OAUTH or 'config_dir' not in account:
        return None, None, None
    path = credentials_path(account)
    try:
        def version(stat):
            return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

        with path.open('rb') as stream:
            before = version(os.fstat(stream.fileno()))
            oauth = json.load(stream).get('claudeAiOauth')
        if not isinstance(oauth, dict) or before != version(path.stat()):
            return None, None, None
        date = _expiry(oauth.get('refreshTokenExpiresAt'), millis=True)
        cleared = (oauth.get('accessToken') == oauth.get('refreshToken') == ''
                   and type(oauth.get('expiresAt')) in (int, float) and oauth['expiresAt'] == 0)
        basis = ('login_ended_time_limit' if oauth.get('loginEnded') == 'time_limit' else
                 'credential_cleared' if cleared else None)
        binding = None
        if account.get('identity') and valid_label(account.get('label')):
            if not same_login_folder(account):
                return None, None, None
            if before != version(path.stat()):
                return None, None, None
            if date or basis or oauth.get('accessToken') or oauth.get('refreshToken'):
                revision = ('grant:' + _iso(date) if date else
                            'file:' + hashlib.sha256(json.dumps(before).encode()).hexdigest())
                binding = {**{k: account[k] for k in ('label', 'identity', 'config_dir')},
                           'mode': mode, 'revision': revision}
        return binding, basis, date
    except (OSError, ValueError, TypeError, AttributeError):
        return None, None, None


def same_login_folder(account):
    current = _folder_identity(account['config_dir'], _read(registry_path()))
    return all(current[k] == account[k] for k in ('label', 'identity', 'config_dir'))


def login_expiry_key(binding):
    """One key per grant; an annual revision stays retired across native folder or identity changes."""
    if binding.get('mode') == ANNUAL_OAUTH:
        binding = {key: binding[key] for key in ('mode', 'label', 'revision')}
    return 'login-expiry:' + hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()


# @beacon[
#   id=opc@known_login_expiry,
#   slice_labels=opc-host-store,opc-claude-host-sessions,
#   kind=ast,
#   comment=Direct read-only SQLite reader opening host.sqlite3 outside the host to look up meta['login-expiry:*'] (falling back to scanning recoveries for pre-revision annual bindings); swallows OSError, sqlite3.Error and ValueError into None.,
# ]
def known_login_expiry(binding, *, db=None, root=None):
    """Read the committed grant fact, including pre-revision-key annual failures; never contact the host."""
    if not binding:
        return None
    key = login_expiry_key(binding)
    sql = 'SELECT value FROM meta WHERE key=?'
    try:
        def read(con):
            row = con.execute(sql, (key,)).fetchone()
            if row or binding.get('mode') != ANNUAL_OAUTH:
                return row
            # Before annual keys were revision-scoped, the hash also included native
            # folder/identity evidence. Recover its exact binding from the existing
            # recovery journal, then require the matching committed meta fact.
            legacy = con.execute("""SELECT json_extract(body, '$.expiry.binding') FROM recoveries
                WHERE json_extract(body, '$.expiry.binding.mode')=?
                  AND json_extract(body, '$.expiry.binding.label')=?
                  AND json_extract(body, '$.expiry.binding.revision')=?""",
                (ANNUAL_OAUTH, binding['label'], binding['revision']))
            for (raw,) in legacy:
                old_key = 'login-expiry:' + hashlib.sha256(
                    json.dumps(json.loads(raw), sort_keys=True).encode()).hexdigest()
                row = con.execute(sql, (old_key,)).fetchone()
                if row and row[0] == ANNUAL_AUTH_FAILED:
                    return row
            return None

        if db is None:
            path = (Path(root) if root is not None else selector_path().parent / 'claude-headless') / 'host.sqlite3'
            with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)) as con:
                row = read(con)
        else:
            row = read(db)
        return row[0] if row and row[0] in EXPIRY_BASES.get(binding['mode'], ()) else None
    except (OSError, sqlite3.Error, ValueError):
        return None


# @beacon[
#   id=opc@claude_login_health,
#   slice_labels=opc-basic,opc-claude-seats,opc-allocator-agent,
#   kind=ast,
#   comment=Projects native sign-in state and its early and late edges. Warns three days before the unchanged earliest cutoff. A native clear or retained expiry applies only to its matching stored login. Unknown expiry stays nonblocking.,
# ]
def login_health(account, auth, *, now=None, expiry_lookup=known_login_expiry):
    """Secret-free sign-in state with a three-day warning lead; an unreadable deadline is not a sign-out."""
    date = _expiry(auth.get('loginExpiresAt'))
    logged_in = auth.get('loggedIn')
    logged_in = logged_in if type(logged_in) is bool else None
    method = auth.get('authMethod')
    method = method if method in ('claude.ai', 'none', 'api_key', 'oauth_token', 'api_key_helper', 'third_party') else None
    binding, native_end, grant = (observe_login(account, STORED_OAUTH) if method in (None, 'claude.ai', 'none')
                                  else (None, None, None))
    date = date or grant
    if native_end == 'credential_cleared' or (native_end and logged_in is not True):
        logged_in = False
    retained = expiry_lookup(binding) if binding else None
    now = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
    start = date - SIGN_IN_WINDOW if date is not None else None
    earliest, latest = _iso(start), _iso(date)
    window = f'earliest cutoff {earliest}, ends by {latest}' if earliest else 'deadline unknown'
    if logged_in is False:
        state, usable, detail = 'signed_out', False, f'signed out; renew now ({window})'
    elif retained or native_end:
        state, usable, detail = 'expired', False, f'native sign-in ended; renew now ({window})'
    elif start is None:
        state, usable, detail = 'unknown', None, 'sign-in deadline unknown'
    elif now >= date:
        state, usable, detail = 'expired', False, f'sign-in cutoff has passed ({window}); renew now'
    elif now >= start:
        state, usable, detail = 'end_window', False, f'inside the sign-in end window ({window}); renew now'
    elif now >= start - LOGIN_LEAD:
        state, usable, detail = 'expiring', True if logged_in else None, f'renew before {earliest} (ends by {latest})'
    elif logged_in is None:
        state, usable, detail = 'unknown', None, f'sign-in state unknown ({window})'
    else:
        state, usable, detail = 'ready', True, f'sign-in ends between {earliest} and {latest}'
    label = account.get('label') or 'default'
    message = f'Claude {label}: {detail}'
    warning = None if state == 'ready' else f'{message}. Steps: {LOGIN_RUNBOOK}'
    return {'label': label, 'logged_in': logged_in, 'auth_method': method, 'state': state, 'usable_for_new_work': usable,
            'window_start_at': earliest, 'expires_at': latest, 'message': message, 'warning': warning,
            'runbook_url': LOGIN_RUNBOOK, **({'expiry_basis': retained or native_end} if retained or native_end else {})}


# @beacon[
#   id=opc@native_claude_auth_status,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read native auth status in exactly one folder, returning only known account fields and a parsed sign-in end. Unset the default directory variable and never relay CLI diagnostics.,
# ]
def auth_status(config_dir=None):
    """Native status; return a whitelist only, never raw CLI diagnostics or credentials."""
    from .launch import CLI, sanitize_environment
    env = account_environment(sanitize_environment(dict(os.environ))[0], {'config_dir': config_dir})
    result = subprocess.run([CLI, 'auth', 'status', '--json'], env=env,
                            capture_output=True, text=True, timeout=30)
    try:
        raw = json.loads(result.stdout)
        answer = {key: raw.get(key) for key in ('loggedIn', 'authMethod', 'apiProvider',
                                               'email', 'accountId', 'subscriptionType')}
    except (ValueError, TypeError, AttributeError):
        raise ValueError('native auth status unavailable; run claude auth status in the terminal') from None
    answer['loginExpiresAt'] = _iso(_expiry(raw.get('loginExpiresAt')))
    return answer


# @beacon[
#   id=opc@resolve_claude_account,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Resolve the same enrolled folders with the default first. Stored OAuth callers verify native monthly Max auth; annual launch resolves registered routing without a working monthly auth probe and checks its own native route later.,
# ]
def resolve_account(label, *, for_launch=False):
    if not valid_label(label):
        raise ValueError('account label must contain only lowercase letters, digits or hyphens')
    registry = _read(registry_path())
    if for_launch and label in registry.get('emails', {}):
        selector = _read(selector_path())
        for directory in dict.fromkeys([None, *registry.get('directories', [])]):
            row = _launch_folder_identity(directory, registry, selector)
            if row['label'] == label:
                return {**row, 'epoch': selector.get('epoch', 0)}
        raise ValueError(f'No enrolled native folder resolves to Claude {label}.')
    expected = registry.get('emails', {}).get(label)
    default = _folder_identity(None, registry)
    if not expected and label == default['label']:
        expected = default['email']
    if not expected:
        raise ValueError(f'{label} is not enrolled; run oc.sh claude_accounts enroll {label} --email EMAIL')
    unreadable = False
    for directory in [None, *registry.get('directories', [])]:
        try:
            status = auth_status(directory)
        except (OSError, ValueError, subprocess.SubprocessError):
            unreadable = True
            continue
        if (status.get('loggedIn') and str(status.get('email') or '').casefold() == expected.casefold()
                and status.get('authMethod') == 'claude.ai' and max_plan(status.get('subscriptionType'))):
            return {**_folder_identity(directory, registry), 'label': label,
                    'epoch': _read(selector_path()).get('epoch', 0), 'email': status['email']}
    if unreadable:
        raise ValueError(f'Claude account {label} sign-in is unknown; check claude_accounts status')
    from .errors import NATIVE_LOGIN_MISSING, coded
    raise coded(ValueError(f'no enrolled native Max login currently holds {label}; check claude_accounts status'),
                NATIVE_LOGIN_MISSING)


# @beacon[
#   id=opc@commit_claude_selection,
#   slice_labels=opc-basic,opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Sole durable selector writer for default-only choice or stopped-host maintenance: compare previous/native truth, fsync replace/parent/readback, retain a monotonic revision and reconcile same-operation restart commits without another epoch.,
# ]
def commit_selection(account, *, expected_previous=None, operation_id=None, target_epoch=None, selection_kind=None):
    """Sole selector writer: compare old truth; same-operation target is sync/readback, not replace.

    Restart callers hold the exclusive transition lock after old-host exit; default-only
    callers hold its shared side plus the brief selector lock. A failed write
    (including after replacement) must still be resolved through ``selection_truth``.
    """
    actual = selector_snapshot()
    selector = actual['value']
    if operation_id and selector.get('operation_id') == operation_id:
        if (selector.get('epoch') != target_epoch or any(
                selector.get(k) != account.get(k) for k in ('label', 'config_dir', 'identity'))
                or not same_account(actual['account'], {**account, 'epoch': target_epoch})):
            raise ValueError('operation stamp exists with a different selector identity')
        # Complete interrupted durability confirmation without another replacement/epoch.
        fd = os.open(selector_path(), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        _sync_parent(selector_path())
        if selector_snapshot() != actual:
            raise OSError('selector changed during durability readback')
        return {**account, **selector}
    if expected_previous is not None and actual != expected_previous:
        raise ValueError('selector/native identity changed from the recorded previous selection')
    value = {key: account.get(key) for key in ('label', 'config_dir', 'identity')}
    epoch = int(selector.get('epoch', 0)) + 1
    if target_epoch is not None and target_epoch != epoch:
        raise ValueError('target selector epoch differs from the recorded next epoch')
    value.update(epoch=epoch, selected_at=time.time())
    if selection_kind:
        value['selection_kind'] = selection_kind
    if operation_id:
        value['operation_id'] = operation_id
    _write(selector_path(), value)
    return {**account, **value}


def private_store_name(name):
    """Account state and local snapshots are not active shared stores."""
    return (name in PRIVATE or name.startswith(('.credentials.', '.claude.json.', 'policy-limits.', 'remote-settings.'))
            or name.endswith('~') or re.search(r'\.(?:bak|backup)(?:[.\-]|$)', name) is not None)


# @beacon[
#   id=opc@claude_account_shared_directory,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Link active non-account stores to canonical ~/.claude; keep backups and native account state private. Default-only upkeep disables preference mirroring entirely so live .claude.json writers are untouched; stopped maintenance/enrollment may mirror the explicit whitelist.,
# ]
def prepare_shared_directory(directory, *, home=None, check_only=False, mirror_preferences=True):
    """Prepare shared links; mirror_preferences=False never reads or rewrites private config."""
    home = Path.home() if home is None else Path(home)
    source, directory = home / '.claude', Path(directory)
    if directory.resolve() == source.resolve():
        raise ValueError('the default directory must remain unset, never prepared as an extra login')
    shared, private = [], []
    # Preflight all conflicts before making a link. Never hide or replace an existing history.
    entries = list(source.iterdir()) if source.exists() else []
    for entry in entries:
        name = entry.name
        if private_store_name(name):
            private.append(name)
            continue
        target = directory / name
        if target.is_symlink() and target.resolve() == entry.resolve():
            shared.append(name)
            continue
        if (target.exists() or target.is_symlink()) and not (name in RELINKABLE and not target.is_dir()):
            raise ValueError(f'{target}: existing store is not the canonical link; preserve/migrate it first')
        shared.append(name)
    # Mixed cache: release notes are installation data, model catalog is account-bound.
    changelog = source / 'cache/changelog.md'
    if changelog.exists():
        cache = directory / 'cache'
        if (cache.exists() or cache.is_symlink()) and not cache.is_dir():
            raise ValueError(f'{cache}: cache must be a directory')
        target = cache / 'changelog.md'
        if target.is_dir():
            raise ValueError(f'{target}: changelog must be a file')
    if mirror_preferences:
        original = _read(home / '.claude.json')
        destination = _read(directory / '.claude.json')
        for key in PREFERENCE_KEYS:
            if key in original:
                destination[key] = original[key]
        projects = destination.setdefault('projects', {})
        for cwd, values in original.get('projects', {}).items():
            own = projects.setdefault(cwd, {})
            for key in PROJECT_KEYS:
                if key in values:
                    own[key] = values[key]
                else:
                    own.pop(key, None)
    result = {'shared': sorted([*shared, *(['cache/changelog.md'] if changelog.exists() else [])]),
              'private': sorted(private), 'project_preferences':
                  'mirrored from default' if mirror_preferences else 'unchanged (live account state)'}
    if check_only:
        return result
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in shared:
        target = directory / name
        if name in RELINKABLE and (target.exists() or target.is_symlink()) and not (
                target.is_symlink() and target.resolve() == (source / name).resolve()):
            target.unlink()
        if not target.is_symlink():
            target.symlink_to(source / name, target_is_directory=(source / name).is_dir())
    if changelog.exists():
        cache.mkdir(exist_ok=True)
        target = cache / 'changelog.md'
        if not target.is_symlink() or target.resolve() != changelog.resolve():
            target.unlink(missing_ok=True)  # disposable release-note cache, never user history/config
            target.symlink_to(changelog)
    if mirror_preferences:
        _write(directory / '.claude.json', destination)
    return result


@contextlib.contextmanager
def selector_lock(*, root=None):
    """Brief serialization of selection capture/commit only, never auth, spawn or live turns."""
    import fcntl
    root = Path(root) if root is not None else Path.home() / '.local/state/opencode-companion/claude-headless'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / 'account-selector.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def capture_selection(*, root=None, for_launch=False):
    """One immutable admission snapshot; compatible with the separate full-restart gate."""
    with transition_lock(root=root, shared=True), selector_lock(root=root):
        return selected_account(for_launch=for_launch) if for_launch else selected_account()


# @beacon[
#   id=opc@fork_login_room,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Parent affinity uses the shared local weekly reading for this exact Claude identity. Below 90 percent with current evidence admits affinity; unknown room takes the default without a network read.,
# ]
def fork_login_room(account, *, now=None):
    """Return (has room, reason) from the offline usage ledger, never a live meter call."""
    now = time.time() if now is None else now
    reading, reason = _weekly_reading(account, now)
    if reading is None:
        return False, reason
    age, percent = reading
    if percent >= 90:
        return False, f'weekly usage is {percent:g}% (parent affinity needs below 90%)'
    return True, f'weekly usage is {percent:g}%, reading {age / 60:.0f} min old'


def conductor_fork_room(account, *, now=None):
    """(keep the base's login, reason) for a Conductor's self-fork (contract [ap:CCKOJZ] §9.2, ruling R4 as
    clarified, R15): the warm cache is the point, so unknown or stale weekly room alone keeps the base's usable
    login; only a current, identity-matched reading at or above 90% moves it to the default (fork_login_room's
    measured rule, never a refusal). Offline ledger reads only."""
    now = time.time() if now is None else now
    reading, unknown = _weekly_reading(account, now)
    if reading is None:
        return True, f"{unknown}: a Conductor fork keeps its base's login (only a current reading at or above 90% moves it)"
    return fork_login_room(account, now=now)


def _weekly_reading(account, now):
    """The current identity-matched weekly reading shared by fork affinity and expiry recovery."""
    try:
        from usage_db_quota import default_db
        with contextlib.closing(sqlite3.connect(default_db().resolve().as_uri() + '?mode=ro', uri=True,
                                               timeout=0.1)) as db:
            row = db.execute(
                "SELECT observed_at, used_percent, resets_at, age_seconds, raw FROM quota_readings "
                "WHERE provider='claude' AND account=? AND window='weekly' "
                "ORDER BY observed_at DESC, sampled_at DESC, id DESC LIMIT 1", (account['label'],)).fetchone()
        if row is None:
            return None, 'weekly room is unknown (no recorded reading)'
        observed, percent, reset, reported_age, raw = row
        payload = json.loads(raw or '{}')
        identity = (payload.get('account') or {}).get('identity')
        if not account.get('identity') or identity != account['identity']:
            return None, 'weekly room is unknown (reading belongs to another or unknown login identity)'
        if (any(type(value) not in (int, float) or not math.isfinite(value) for value in (observed, percent, reset))
                or percent < 0):
            return None, 'weekly room is unknown (incomplete recorded reading)'
        age = max(now - observed, reported_age or 0)
        if observed > now or age > 7200 or reset <= now:
            return None, 'weekly room is unknown (recorded reading is stale or its window ended)'
        return (age, percent), None
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, ImportError):
        return None, 'weekly room is unknown (recorded meter unavailable)'


# @beacon[
#   id=opc@capture_fork_account,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The shared parent-login and credential-route decision for every native fork and a resumed fork's own record. Match identity across relabels and keep the same-model monthly or annual route with fresh weekly room below 90%; retain the existing Conductor exception for unknown room (R15). Otherwise use the captured new-work default without changing selection.,
# ]
def capture_fork_account(record, model, *, login='parent', root=None, for_launch=False):
    """One fork-only account decision; explicit labels retain ordinary quota admission.

    A kept parent login is recognised by its identity: a label renamed since the parent's launch
    (``default`` → ``personal`` on enrollment) still matches, provided the new label is enrolled.
    The decision also carries ``route``, the parent generation's own credential mode, which the
    launch uses instead of the label's usual route: Claude Code renders one login's monthly sign-in
    and its annual token as different request bytes, so a fork on the other route reads none of the
    parent's prompt cache. A parent without a recorded route keeps the label's usual route. A monthly
    sign-in the launch would refuse (inside its end window, or ended) is not kept: a cold fork on the
    default beats a refused one. ``record`` is the actual base record (Host.fork_base), or a resumed fork's own: a
    ``conductor`` one keeps its login on unknown or stale weekly room (conductor_fork_room), a Manager's
    needs fresh room (fork_login_room); a resume's own record keeps the Manager rule."""
    from .controls import compare_model
    default = capture_selection(root=root, for_launch=for_launch)
    decision = {'requested': login, 'source': 'default', 'reason': 'explicit default'}
    account = default
    if login not in ('parent', 'default'):
        account = resolve_account(login, for_launch=for_launch)
        decision.update(source='explicit', reason='explicit override')
    elif login == 'parent':
        effective = (record.get('actual_model') or (record.get('controls_effective') or {}).get('model')
                     or record.get('requested_model'))
        if compare_model(model, effective) != 'match':
            decision['reason'] = 'model differs or is unknown; no same-model cache benefit'
        else:
            previous = record.get('account') or {}
            route = (record.get('credential_binding') or {}).get('mode')
            route = route if route in (STORED_OAUTH, ANNUAL_OAUTH) else None
            try:
                registry = _read(registry_path())
                labels = registry.get('emails', {})
                annual = for_launch and (route == ANNUAL_OAUTH or (route is None and previous.get('label') in labels))
                directory = previous.get('config_dir')
                current = (_launch_folder_identity(directory, registry, previous) if annual
                           else _folder_identity(directory, registry))
                relabelled = current['label'] != previous.get('label')
                if (not previous.get('identity') or current['identity'] != previous['identity']
                        or (relabelled and current['label'] not in labels)
                        or (not annual and not current['login_at'])):
                    raise ValueError('recorded login changed or is not logged in')
                if route == STORED_OAUTH and login_health(
                        current, {'loggedIn': True, 'authMethod': 'claude.ai'},
                        expiry_lookup=lambda binding: known_login_expiry(binding, root=root),
                )['usable_for_new_work'] is False:
                    # The launch would refuse this sign-in; a cold fork on the default beats no fork.
                    decision['reason'] = ("the parent's monthly sign-in is ending or ended, so the fork cannot "
                                          'keep its route (another route starts cold)')
                else:
                    room, reason = (conductor_fork_room(current) if record.get('role') == 'conductor'
                                    else fork_login_room(current))
                    decision['reason'] = reason
                    if room:
                        account = {**current, 'epoch': previous.get('epoch')}
                        decision['source'] = 'parent'
                        if route:
                            decision['route'] = route
                        if relabelled:
                            decision['relabelled_from'] = previous.get('label')
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                decision['reason'] = 'recorded login is unavailable or its identity changed'
    decision['label'] = account.get('label')
    return account, decision


# @beacon[
#   id=opc@use_claude_account_for_new_work,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Atomically choose an enrolled login for future native generations under a brief selector lock; shared links only, no private config rewrite, live-process settlement, restart receipt, credential copying or inference.,
# ]
def use_for_new_work(account, *, root=None):
    """Commit a default, not a migration: admitted launches and live owners retain their login.

    The caller resolves the enrolled native login before entry. Auth/preflight/spawn never
    holds selector_lock; the shared maintenance gate coexists with ordinary launches.
    """
    with transition_lock(root=root, shared=True):
        with selector_lock(root=root):
            if account.get('config_dir'):
                prepare_shared_directory(account['config_dir'], mirror_preferences=False)
            previous = selector_snapshot()
            if all(previous['account'].get(key) == account.get(key) for key in ('config_dir', 'identity')):
                return {'changed': False, 'account': selected_account()}
            selected = commit_selection(account, expected_previous=previous, selection_kind='default_only')
            return {'changed': True, 'account': selected}


@contextlib.contextmanager
def transition_lock(*, root=None, shared=False):
    """One POSIX transition; a new launch refuses briefly instead of racing the stop."""
    import fcntl
    root = Path(root) if root is not None else Path.home() / '.local/state/opencode-companion/claude-headless'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / 'account-transition.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            from .errors import TRANSITION_IN_PROGRESS, coded
            raise coded(RuntimeError('Claude account/host transition in progress; retry after it settles'),
                        TRANSITION_IN_PROGRESS) from None
        yield
    finally:
        os.close(fd)


@contextlib.asynccontextmanager
async def launch_gate(root):
    with transition_lock(root=root, shared=True):
        yield


# @beacon[
#   id=opc@claude_account_enroll,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Enroll any lowercase account label through one native browser login into its linked extra folder, or label the matching default; verify the approved Max email and preserve every existing email mapping and the active selector without inferring an other account.,
# ]
def enroll(label, email):
    if not valid_label(label):
        raise ValueError('account label must contain only lowercase letters, digits or hyphens')
    email = email.casefold()
    registry = _read(registry_path())
    default = auth_status()
    default_email = str(default.get('email') or '').casefold()
    if not default.get('loggedIn') or not default_email:
        raise ValueError('identify/sign into the existing default account first')
    if default_email == email:
        registry.setdefault('emails', {})[label] = email
        _write(registry_path(), registry)
        return {'label': label, 'config_dir': None, 'auth': default}
    directory = Path.home() / ('.claude-' + label)
    links = prepare_shared_directory(directory)
    from .launch import CLI, sanitize_environment
    env = account_environment(sanitize_environment(dict(os.environ))[0], {'config_dir': str(directory)})
    # Inherit the operator's terminal for the native link/code flow, never capture a secret.
    code = subprocess.call([CLI, 'auth', 'login', '--claudeai', '--email', email], env=env)
    if code:
        raise ValueError(f'native login exited {code}; selector unchanged')
    actual = auth_status(str(directory))
    if str(actual.get('email') or '').casefold() != email or not max_plan(actual.get('subscriptionType')):
        raise ValueError('the approved login is not the requested Max email; registry/selector unchanged')
    links = prepare_shared_directory(directory)  # native login keeps its own identity; restore canonical preferences
    registry.setdefault('emails', {})[label] = email
    registry['directories'] = list(dict.fromkeys([*registry.get('directories', []), str(directory)]))
    _write(registry_path(), registry)
    return {'label': label, 'config_dir': str(directory), 'auth': actual, **links}


# @beacon[
#   id=opc@claude_login_rows,
#   slice_labels=opc-basic,opc-claude-seats,opc-allocator-agent,
#   kind=ast,
#   comment=Reads each enrolled native folder once with the default variable unset; joins native identity and matching expiry evidence to each label without changing selection or renewing quota.,
# ]
def login_rows(registry=None, *, now=None, expiry_lookup=known_login_expiry):
    registry = _read(registry_path()) if registry is None else registry
    emails = registry.get('emails', {})
    rows = []
    unresolved = set()
    for directory in dict.fromkeys([None, *registry.get('directories', [])]):
        try:
            auth = auth_status(directory)
        except (OSError, ValueError, subprocess.SubprocessError):
            auth = {'loggedIn': None}
        try:
            row = _folder_identity(directory, registry)
        except (OSError, ValueError, TypeError, AttributeError):
            row = {'config_dir': directory, 'identity': None, 'login_at': None, 'email': None}
        email = str(auth.get('email') or row.get('email') or '').casefold()
        row['label'] = next((k for k, v in emails.items() if v.casefold() == email),
                            'default' if directory is None else 'unmapped')
        if directory is not None and not email and auth.get('loggedIn') is not True:
            # The registry listed this folder, and enroll() names extra folders this way.
            # This is not permission to guess which email once occupied the canonical folder.
            row['label'] = next((k for k in emails if valid_label(k)
                                 and Path(directory) == Path.home() / ('.claude-' + k)), 'unmapped')
        if directory is not None and row['label'] not in emails:
            if auth.get('loggedIn') is None:
                unresolved.add(directory)
            continue  # an unregistered email in an old extra folder is not a selectable account label
        if not any(prior['label'] == row['label'] for prior in rows):
            rows.append({**row, 'auth': auth, 'login': login_health(row, auth, now=now, expiry_lookup=expiry_lookup)})
        if auth.get('loggedIn') is None and not email:
            unresolved.add(directory)
    for label, email in emails.items():
        if not any(row['label'] == label for row in rows):
            row = {'label': label, 'email': email}
            auth = {'loggedIn': None if unresolved else False}
            rows.append({**row, 'auth': auth, 'login': login_health(row, auth, now=now, expiry_lookup=expiry_lookup)})
    return rows


# @beacon[
#   id=opc@claude_expiry_recovery_peer,
#   slice_labels=opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Choose one verified stored Max route for an exact login recovery. Annual auth failure prefers the same registered account, then a peer. Stored expiry still requires a different login. Current quota evidence ranks usable candidates and never initiates recovery.,
# ]
def recovery_peer(failed, records, *, now, expiry_lookup=known_login_expiry):
    from oc_backend import quota_snapshot
    from .supervision import usage_lockout

    registry = _read(registry_path())
    epoch = _read(selector_path()).get('epoch', 0)
    annual_failure = failed.get('mode') == ANNUAL_OAUTH
    peers = []
    for row in login_rows(registry, now=now, expiry_lookup=expiry_lookup):
        auth, login = row['auth'], row['login']
        same_label = row['label'] == failed['label']
        if (not row.get('identity')
                or auth.get('loggedIn') is not True or auth.get('authMethod') != 'claude.ai'
                or auth.get('apiProvider') != 'firstParty' or not max_plan(auth.get('subscriptionType'))
                or login['usable_for_new_work'] is False):
            continue
        if annual_failure:
            email = registry.get('emails', {}).get(row['label'])
            if (not email or str(auth.get('email') or '').casefold() != email.casefold()
                    or (not same_label and row.get('config_dir') == failed['config_dir'])):
                continue
        elif any(row.get(k) == failed[k] for k in ('label', 'config_dir', 'identity')):
            continue
        account = {**{k: row[k] for k in ('label', 'config_dir', 'identity', 'login_at')}, 'epoch': epoch}
        if annual_failure:
            account['email'] = email.casefold()  # Private comparator for the host's chosen stored preflight.
        reading, _ = _weekly_reading(account, now)
        age, percent = reading if reading else (math.inf, None)
        frames = [r for r in records if (r.get('last_rate_limit_account') or {}).get('identity') == row['identity']]
        snap = quota_snapshot(frames, now, login_at=account['login_at'], account=account)
        if snap['known']:
            fact = next((r['last_rate_limit_info'] for r in frames if r.get('execution_id') == snap['source']), {})
            lockout = usage_lockout(fact, now)
            if lockout and lockout['resets_at'] is not None:
                continue
            at, week = snap['as_of'], snap['windows'].get('seven_day') or {}
            value, reset = week.get('utilization'), week.get('resets_at')
            if (type(at) in (int, float) and 0 <= now - at <= min(age, 7200)
                    and type(value) in (int, float) and math.isfinite(value) and value >= 0
                    and type(reset) in (int, float) and reset > now):
                percent = 100 * value
        if percent is None or percent < 100:
            peers.append((not (annual_failure and same_label),
                          math.inf if percent is None else percent, row['label'], account))
    return min(peers)[3] if peers else None


def status():
    return {'active': selected_account(), 'accounts': login_rows()}


# @beacon[
#   id=opc@claude_login_statuses,
#   slice_labels=opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Read the existing public monthly health rows. The host deadline observer also requests separate annual warnings for the same named rows; quota and eligibility callers keep the monthly projection.,
# ]
def login_statuses(*, now=None, include_annual=False):
    """Warning observations contain neither folder paths nor credential material."""
    try:
        rows = login_rows(now=now)
    except (OSError, ValueError, TypeError, AttributeError):
        return [login_health({'label': 'accounts'}, {}, now=now)]
    logins = [row['login'] for row in rows]
    if include_annual:
        from .login_warnings import annual_warning

        logins.extend(annual_warning(row['label'], now=now) for row in rows if valid_label(row['label']))
    return logins
