"""Own native setup-token enrollment and its private read for one launch."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from threading import Lock
from uuid import uuid4

from . import accounts, login_flow


_SCHEMA = 'claude-annual-enrollment/1'
_LIFETIME = timedelta(days=365)  # Native setup-token's default duration, not a calendar anniversary.
_REVISION = re.compile(r'[0-9a-f]{32}')
_EXCHANGE_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
_NETWORK_ENV = ('http_proxy', 'https_proxy', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY',
                'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS')


def _record_path(label):
    if not accounts.valid_label(label):
        raise ValueError('account label must contain only lowercase letters, digits or hyphens')
    return accounts.selector_path().parent / 'claude-annual-enrollments' / (label + '.json')


def _utc_now():
    return datetime.now(timezone.utc)


def _view(label, phase, *, deadline=None, revision=None, authorization_url=None):
    result = {'label': label, 'phase': phase, 'deadline': deadline, 'revision': revision}
    if authorization_url is not None:
        result['authorization_url'] = authorization_url
    return result


def _store(label, token):
    # Sample the local clock after the complete native success frame and a clean exit.
    minted_at = _utc_now()
    deadline, revision = accounts._iso(minted_at + _LIFETIME), uuid4().hex
    accounts._write(_record_path(label), {
        'schema': _SCHEMA, 'label': label, 'minted_at': accounts._iso(minted_at),
        'deadline': deadline, 'revision': revision, 'token': token,
    })
    return _view(label, 'stored', deadline=deadline, revision=revision)


def _record_fields(record, label):
    minted = accounts._expiry(record.get('minted_at'))
    deadline = accounts._expiry(record.get('deadline'))
    revision, token = record.get('revision'), record.get('token')
    if (record.get('schema') == _SCHEMA and record.get('label') == label
            and minted is not None and deadline == minted + _LIFETIME
            and isinstance(revision, str) and _REVISION.fullmatch(revision)
            and isinstance(token, str) and token and '\0' not in token):
        return minted, deadline, revision, token
    return None


@dataclass(frozen=True, slots=True)
class _LaunchCredential:
    label: str
    revision: str
    expected_email: str = field(repr=False)
    token: str = field(repr=False)


class AnnualCredentialUnavailable(ValueError):
    """Capture is unavailable, or this exact revision has a committed native auth failure."""

    def __init__(self, label, expected_email, *, revoked=False):
        self.expected_email = expected_email
        self.revoked = revoked
        super().__init__(f'Claude {label}: the registered annual credential is not available in its private store.')


# @beacon[
#   id=opc@capture_launch_credential,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Capture one registered label's private annual revision from one open file unless its committed auth failure retired it. Replacement admits a new revision; the local end estimate is not an auth verdict.,
# ]
def capture_launch_credential(label, revision=None):
    """Take an unretired exact revision, without a status-then-secret read."""
    path = _record_path(label)
    expected_email = accounts._read(accounts.registry_path()).get('emails', {}).get(label)
    if not isinstance(expected_email, str) or not expected_email:
        if revision is None:
            return None  # Not a registered annual account; retain the legacy native route.
        raise ValueError('The requested annual revision has no registered account.')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            mode = os.fstat(stream.fileno())
            if stat.S_ISREG(mode.st_mode) and mode.st_uid == os.getuid() and not mode.st_mode & 0o077:
                fields = _record_fields(json.load(stream), label)
                if fields and (revision is None or fields[2] == revision):
                    if accounts.known_login_expiry(
                            {'mode': accounts.ANNUAL_OAUTH, 'label': label, 'revision': fields[2]}):
                        raise AnnualCredentialUnavailable(label, expected_email.casefold(), revoked=True)
                    return _LaunchCredential(label, fields[2], expected_email.casefold(), fields[3])
    except AnnualCredentialUnavailable:
        raise
    except (OSError, ValueError, AttributeError, OverflowError):
        pass
    raise AnnualCredentialUnavailable(label, expected_email.casefold())


# @beacon[
#   id=opc@claude_annual_enrollment_status,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Project annual metadata and the committed revocation of its exact revision. Revoked work uses verified monthly sign-in until setup-token stores a replacement; a date estimate alone is not an auth verdict.,
# ]
def status(label):
    """Read public enrollment and revision revocation facts, never a token or native diagnostic."""
    path = _record_path(label)
    missing = object()
    try:
        record = accounts._read(path, default=missing)
        if record is missing:
            return {**_view(label, 'not_enrolled'), 'minted_at': None}
        fields = _record_fields(record, label)
        if fields:
            minted, deadline, revision, _ = fields
            phase = 'expired' if _utc_now() >= deadline else 'stored'
            revoked = accounts.known_login_expiry(
                {'mode': accounts.ANNUAL_OAUTH, 'label': label, 'revision': revision})
            if revoked:
                return {**_view(label, 'revoked', deadline=accounts._iso(deadline), revision=revision),
                        'minted_at': accounts._iso(minted),
                        'warning': (f"Claude {label}: annual token revoked. New work uses this account's verified "
                                    f'monthly sign-in. Re-mint it with oc.sh claude_accounts setup-token {label}.')}
            return {**_view(label, phase, deadline=accounts._iso(deadline), revision=revision),
                    'minted_at': accounts._iso(minted)}
    except (OSError, ValueError, AttributeError, OverflowError):
        pass
    return {**_view(label, 'unknown'), 'minted_at': None}


def _native_exchange():
    from .launch import CLI

    # Do not consult or write any native account folder. Do not inherit credential,
    # desktop browser, debug, settings or session overrides from the calling shell.
    with tempfile.TemporaryDirectory(prefix='claude-setup-token-') as home:
        env = {key: os.environ[key] for key in _NETWORK_ENV if key in os.environ}
        env.update(HOME=home, TMPDIR=home, CLAUDE_CONFIG_DIR=str(Path(home) / '.claude'),
                   PATH=os.defpath, TERM='xterm-256color', LANG='C.UTF-8',
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', CLAUDE_CODE_DEBUG_LOG_LEVEL='error')
        # Route the native debug sink to the private PTY, not a disk log.
        return (yield from login_flow._manual_exchange([CLI, '--debug-to-stderr', 'setup-token'],
                                                       env, setup_token=True, cwd=home))


class Enrollment:
    """An in-memory start/paste/result handle, not a browser payload."""

    def __init__(self, label, exchange):
        self._label, self._exchange = label, exchange
        self._lock = Lock()
        try:
            url = next(exchange)
        except _EXCHANGE_ERRORS:
            self._state = _view(label, 'failed')
        else:
            self._state = _view(label, 'awaiting_code', authorization_url=url)

    def result(self):
        """Return a fresh snapshot; the authorization link is only for the waiting step."""
        return dict(self._state)

    def paste(self, code):
        """Submit the one private code and wait for the native result and store write."""
        with self._lock:
            if self._state['phase'] != 'awaiting_code':
                return self.result()
            self._state = _view(self._label, 'completing')
        outcome = _view(self._label, 'failed')
        try:
            self._exchange.send(code)
        except StopIteration as finished:
            try:
                outcome = _store(self._label, finished.value)
            except _EXCHANGE_ERRORS:
                pass  # Read status if a write could not be confirmed; replace may have completed.
        except _EXCHANGE_ERRORS:
            pass  # Never surface native diagnostics, the paste or a bearer.
        finally:
            self._state = outcome
        return self.result()

    def close(self):
        """Release an abandoned pre-paste exchange, with no effect on stored credentials."""
        with self._lock:
            if self._state['phase'] == 'awaiting_code':
                self._state = _view(self._label, 'cancelled')
                self._exchange.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# @beacon[
#   id=opc@claude_annual_enrollment_start,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Start one registered label's native setup-token exchange in an empty home. The server handle accepts a private paste and exposes only the transient link and sanitized result; a confirmed mint is atomically stored without changing monthly login or host auth.,
# ]
def start(label):
    """Wait for the native manual authorization link, then return the server-side flow handle."""
    _record_path(label)  # Enforce the existing label vocabulary before touching native state.
    try:
        registered = accounts._read(accounts.registry_path()).get('emails', {})
    except (OSError, ValueError, AttributeError):
        raise ValueError('Could not read the Claude account registry.') from None
    if not isinstance(registered, dict) or label not in registered:
        raise ValueError('No registered Claude account for this label; check claude_accounts status.')
    return Enrollment(label, _native_exchange())
