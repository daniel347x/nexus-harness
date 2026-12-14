"""Private browser handoff to the native monthly and annual Claude adapters."""
from datetime import datetime, timezone
from queue import SimpleQueue
import re
import threading
from urllib.parse import urlsplit

from claude_headless import annual_enrollment
from claude_headless.accounts import LOGIN_RUNBOOK, _iso, valid_label
from claude_headless.login_flow import renew_login
from claude_headless.login_warnings import WARNING_STATES, annual_warning_at
from claude_reader import ReaderError


def _date(value):
    """Only a timezone-bearing timestamp, normalized to UTC, crosses the wire."""
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return date.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z') if date.tzinfo else None
    except (ValueError, OverflowError):
        return None


def public_login(value, label, *, verified=False):
    """The native sign-in window, never the free-form message, auth payload or folder."""
    if not isinstance(value, dict) or value.get('label') != label:
        value = {}
    state = value.get('state')
    early = _date(value.get('window_start_at'))
    final = _date(value.get('expires_at'))
    if state == 'ready' and not (early and final and early <= final):
        state = 'unknown'
    return {'state': state if state in ('ready', *WARNING_STATES) else 'unknown',
            'window_start_at': early, 'expires_at': final, 'runbook_url': LOGIN_RUNBOOK,
            'verified': verified and value.get('logged_in') is True and value.get('auth_method') == 'claude.ai'}


def _annual_fields(value):
    revision = value.get('revision')
    return {'deadline': _date(value.get('deadline')),
            'revision': revision if isinstance(revision, str) and re.fullmatch(r'[0-9a-f]{32}', revision) else None}


def public_annual(value, label):
    """Project named annual metadata, retained revocation and the estimated warning threshold."""
    if not isinstance(value, dict) or value.get('label') != label:
        value = {}
    phase = value.get('phase')
    reading = {'phase': phase if phase in ('stored', 'expired', 'revoked', 'not_enrolled') else 'unknown',
               **_annual_fields(value), 'minted_at': _date(value.get('minted_at'))}
    warn_at = _iso(annual_warning_at(reading))
    if phase in ('stored', 'expired') and warn_at is None:
        reading['phase'] = 'unknown'
    return {**reading, 'warn_at': warn_at}


class _MonthlyFlow:
    """Bridge one blocking PTY callback to separate start, paste and close requests."""

    def __init__(self, label, renew):
        self.first = SimpleQueue()
        self.input = SimpleQueue()
        self.finished = SimpleQueue()
        threading.Thread(target=self._run, args=(label, renew), daemon=True, name='claude-sign-in').start()

    def _run(self, label, renew):
        waiting = False

        def request_code(url):
            nonlocal waiting
            waiting = True
            self.first.put({'label': label, 'phase': 'awaiting_code', 'authorization_url': url})
            return self.input.get()  # Take the one transient input out of the queue.

        try:
            login = public_login(renew(label, request_code), label, verified=True)
            outcome = {'label': label, 'phase': 'verified', 'login': login} if login['verified'] and waiting else None
        except Exception:
            outcome = None  # Native exceptions may contain private details. Never forward them.
        (self.finished if waiting else self.first).put(outcome or {'label': label, 'phase': 'failed'})

    def result(self):
        return self.first.get()

    def paste(self, code):
        self.input.put(code)
        del code
        return self.finished.get()

    def close(self):
        self.input.put(None)  # The unchanged callback adapter closes its own PTY.


class _Attempt:
    def __init__(self, label, mode):
        self.label, self.mode = label, mode
        self.flow = None
        self.phase = 'starting'


def _authorization_link(value):
    """The adapter supplies the provider link; a diagnostic or private path isn't a link."""
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == 'https' and url.hostname and url.username is None and url.password is None:
            return value
    except ValueError:
        pass
    return None


# @beacon[
#   id=opc-pane@LoginRenewals,
#   slice_labels=opc-pane,opc-provider-billing,opc-manager,
#   kind=ast,
#   comment=In-RAM browser OAuth renewal manager (lost on App restart; account status never consults it): binds each flowId to one Claude label and native monthly callback or annual enrollment flow, returning the authorization link before human action and consuming one POST paste without holding the account status lock.,
# ]
class LoginRenewals:
    """Only active attempt objects live here; account status reads never consult this map."""

    def __init__(self, *, monthly=renew_login, annual_start=annual_enrollment.start):
        self.monthly = monthly
        self.annual_start = annual_start
        self._attempts = {}
        self._lock = threading.Lock()

    # @beacon[
    #   id=opc-pane@LoginRenewals.request,
    #   slice_labels=opc-pane,opc-manager,opc-provider-billing,
    #   kind=ast,
    #   comment=Validate schemaVersion=1 Claude renewal JSON (action start/paste/close, mode monthly/annual, flowId) and dispatch to in-RAM _attempts, starting _MonthlyFlow or annual_enrollment.start to return authorization_url or consuming a pasted authorization code.,
    # ]
    def request(self, args):
        """Validate the existing guarded JSON transport, then dispatch one explicit action."""
        action = args.get('action') if isinstance(args, dict) else None
        fields = {'schemaVersion', 'backend', 'action', 'account', 'mode', 'flowId'}
        if (action not in ('start', 'paste', 'close') or
                set(args) != (fields | {'code'} if action == 'paste' else fields) or
                type(args['schemaVersion']) is not int or args['schemaVersion'] != 1 or
                args['backend'] != 'claude' or args['mode'] not in ('monthly', 'annual') or
                not valid_label(args['account']) or not isinstance(args['flowId'], str) or
                not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', args['flowId'])):
            raise ReaderError(400, 'schema', 'invalid Claude renewal request')
        label, mode, key = args['account'], args['mode'], args['flowId']
        if action == 'start':
            result = self._start(key, label, mode)
        elif action == 'paste':
            code = args.pop('code')
            if not isinstance(code, str) or not code.strip():
                raise ReaderError(400, 'schema', 'paste the code from the authorization page')
            result = self._paste(key, label, mode, code)
        else:
            result = self._close(key, label, mode)
        return {'schemaVersion': 1, 'backend': 'claude-renewal', 'label': label, 'mode': mode, 'flowId': key, **result}

    def _start(self, key, label, mode):
        attempt = _Attempt(label, mode)
        with self._lock:
            if key in self._attempts:
                raise ReaderError(409, 'identity', 'this renewal attempt is already open')
            self._attempts[key] = attempt
        flow = None
        try:
            flow = self.annual_start(label) if mode == 'annual' else _MonthlyFlow(label, self.monthly)
            snapshot = flow.result()
            link = (_authorization_link(snapshot.get('authorization_url'))
                    if snapshot.get('label') == label and snapshot.get('phase') == 'awaiting_code' else None)
        except Exception:
            link = None
        with self._lock:
            current = self._attempts.get(key) is attempt
            if current and link:
                attempt.flow, attempt.phase = flow, 'awaiting_code'
                return {'phase': 'awaiting_code', 'authorization_url': link,
                        **({'deadline': None, 'revision': None} if mode == 'annual' else {})}
            if current:
                del self._attempts[key]
        self._release(flow)
        return {'phase': 'failed' if current else 'cancelled'}

    def _paste(self, key, label, mode, code):
        with self._lock:
            attempt = self._attempts.get(key)
            if (attempt is None or (attempt.label, attempt.mode) != (label, mode) or
                    attempt.phase != 'awaiting_code'):
                raise ReaderError(409, 'not-waiting', 'this renewal is no longer waiting for a code')
            attempt.phase = 'completing'
        try:
            snapshot = attempt.flow.paste(code)
            if snapshot.get('label') == label:
                if mode == 'monthly' and snapshot.get('phase') == 'verified':
                    return {'phase': 'verified', 'login': snapshot['login']}
                if mode == 'annual' and snapshot.get('phase') == 'stored':
                    return {'phase': 'stored', **_annual_fields(snapshot)}
        except Exception:
            pass  # No native output or submitted input in the failure reply.
        finally:
            with self._lock:
                del self._attempts[key]
        return {'phase': 'failed'}

    def _close(self, key, label, mode):
        with self._lock:
            attempt = self._attempts.get(key)
            if attempt is None:
                return {'phase': 'cancelled'}
            if (attempt.label, attempt.mode) != (label, mode):
                raise ReaderError(409, 'identity', 'this renewal belongs to another login or mode')
            if attempt.phase == 'completing':
                return {'phase': 'completing'}  # Closing the surface never interrupts a submitted renewal.
            del self._attempts[key]
        self._release(attempt.flow)
        return {'phase': 'cancelled'}

    @staticmethod
    def _release(flow):
        if flow is not None:
            try:
                flow.close()
            except Exception:
                pass  # A process may have just exited. Do not disclose its diagnostics.
