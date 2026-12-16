"""Monthly Claude login renewal through Unit 3's one browser sign-in flow.

The pane never infers a login's health here. ``Room.login_watch_health()`` and ``Room.login_signins()``
own the recorded login rows and ``claude_headless.accounts.commit_selection`` owns the selector; this
module only drives one monthly renewal at Dan's press, through Unit 3's
``claude_headless.login_flow.renew_login``. An attempt exists in RAM only while its browser handoff is
open (link shown, one code to paste, then closed), and account status never consults it — a lost App
restart loses only an unfinished handoff, never a recorded fact.

Annual enrollment is deleted by Dan's ruling ``[ap:Q4HQ4X]``: a request naming it is refused by name,
and no annual field is projected anywhere.
"""
from __future__ import annotations

from queue import SimpleQueue
import re
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from claude_reader import ReaderError

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless.accounts import valid_label  # noqa: E402
from claude_headless.login_flow import renew_login  # noqa: E402


def _failure(error):
    """One failed renewal's own words: our ValueError prose, otherwise only the error's name.

    Native processes may put private diagnostics in an exception message, so only the class name of an
    unexpected error crosses the wire; a ValueError is raised by our own flow with prose meant for Dan.
    """
    if isinstance(error, ValueError):
        return str(error)[:300]
    return type(error).__name__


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


class _MonthlyFlow:
    """Bridge one blocking native callback to separate start, paste and close requests.

    The native renewal blocks inside its own process until the browser paste arrives; this object is the
    live handoff's own handle, not a store and not a daemon: it holds the three queue edges the request
    handlers talk to and nothing survives past the attempt's close or completion.
    """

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
            renew(label, request_code)  # Unit 3 verifies the finished login and raises its own error by name
            outcome = {'label': label, 'phase': 'verified'}
        except Exception as error:  # noqa: BLE001 - a failed flow answers its own error by name, never a silent None
            outcome = {'label': label, 'phase': 'failed', 'error': _failure(error)}
        (self.finished if waiting else self.first).put(outcome)

    def result(self):
        return self.first.get()

    def paste(self, code):
        self.input.put(code)
        del code
        return self.finished.get()

    def close(self):
        self.input.put(None)  # The unchanged callback adapter closes its own native flow.


class _Attempt:
    def __init__(self, label):
        self.label = label
        self.flow = None
        self.phase = 'starting'


# @beacon[
#   id=opc-pane@LoginRenewals,
#   slice_labels=opc-pane,opc-provider-billing,opc-manager,
#   kind=ast,
#   comment=In-RAM browser handoff for one monthly Claude renewal at a time (lost on App restart; account status never consults it): binds each flowId to one label and Unit 3's login_flow.renew_login, returning the authorization link before human action and consuming one POST paste without holding any account status read. Annual enrollment is gone (Dan [ap:Q4HQ4X]).,
# ]
class LoginRenewals:
    """Only an open attempt lives here; account status reads never consult this map."""

    def __init__(self, *, monthly=renew_login):
        self.monthly = monthly
        self._attempts = {}
        self._lock = threading.Lock()

    # @beacon[
    #   id=opc-pane@LoginRenewals.request,
    #   slice_labels=opc-pane,opc-manager,opc-provider-billing,
    #   kind=ast,
    #   comment=Validate schemaVersion=1 monthly Claude renewal JSON (action start/paste/close, mode monthly, flowId) and dispatch to the in-RAM _attempts: start one monthly native flow for the authorization link, consume one pasted code, or close a handoff. An annual request refuses by name (retired per [ap:Q4HQ4X]).,
    # ]
    def request(self, args):
        """Validate the existing guarded JSON transport, then dispatch one explicit action."""
        action = args.get('action') if isinstance(args, dict) else None
        fields = {'schemaVersion', 'backend', 'action', 'account', 'mode', 'flowId'}
        if (action not in ('start', 'paste', 'close') or
                set(args) != (fields | {'code'} if action == 'paste' else fields) or
                type(args['schemaVersion']) is not int or args['schemaVersion'] != 1 or
                args['backend'] != 'claude' or not isinstance(args.get('mode'), str) or
                not valid_label(args.get('account')) or not isinstance(args.get('flowId'), str) or
                not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', args['flowId'])):
            raise ReaderError(400, 'schema', 'invalid Claude renewal request')
        if args['mode'] != 'monthly':
            raise ReaderError(400, 'schema', 'annual enrollment is retired; only monthly Claude renewal exists')
        label, key = args['account'], args['flowId']
        if action == 'start':
            result = self._start(key, label)
        elif action == 'paste':
            code = args.pop('code')
            if not isinstance(code, str) or not code.strip():
                raise ReaderError(400, 'schema', 'paste the code from the authorization page')
            result = self._paste(key, label, code)
        else:
            result = self._close(key, label)
        return {'schemaVersion': 1, 'backend': 'claude-renewal', 'label': label, 'mode': 'monthly',
                'flowId': key, **result}

    def _start(self, key, label):
        attempt = _Attempt(label)
        with self._lock:
            if key in self._attempts:
                raise ReaderError(409, 'identity', 'this renewal attempt is already open')
            self._attempts[key] = attempt
        flow = None
        try:
            flow = _MonthlyFlow(label, self.monthly)
            snapshot = flow.result()
            link = (_authorization_link(snapshot.get('authorization_url'))
                    if snapshot.get('label') == label and snapshot.get('phase') == 'awaiting_code' else None)
        except Exception as error:  # noqa: BLE001 - a handoff that could not start answers by name
            self._discard(key, attempt)
            close_error = self._release(flow)
            return {'phase': 'failed', 'error': _failure(error),
                    **({'closeError': close_error} if close_error else {})}
        with self._lock:
            current = self._attempts.get(key) is attempt
            if current and link:
                attempt.flow, attempt.phase = flow, 'awaiting_code'
                return {'phase': 'awaiting_code', 'authorization_url': link}
            if current:
                del self._attempts[key]
        close_error = self._release(flow)
        answer = {'phase': 'failed' if current else 'cancelled'}
        if not link and current:
            answer['error'] = snapshot.get('error') or 'the renewal did not offer an authorization link'
        if close_error:
            answer['closeError'] = close_error
        return answer

    def _paste(self, key, label, code):
        with self._lock:
            attempt = self._attempts.get(key)
            if (attempt is None or attempt.label != label or attempt.phase != 'awaiting_code'):
                raise ReaderError(409, 'not-waiting', 'this renewal is no longer waiting for a code')
            attempt.phase = 'completing'
        try:
            snapshot = attempt.flow.paste(code)
            if snapshot.get('label') == label and snapshot.get('phase') == 'verified':
                outcome = {'phase': 'verified'}
            else:
                outcome = {'phase': 'failed', 'error': snapshot.get('error') or 'the renewal was not verified'}
        except Exception as error:  # noqa: BLE001 - no native output or submitted input in the failure reply
            outcome = {'phase': 'failed', 'error': _failure(error)}
            close_error = self._release(attempt.flow)
            if close_error:
                outcome['closeError'] = close_error
        finally:
            with self._lock:
                self._attempts.pop(key, None)
        return outcome

    def _close(self, key, label):
        with self._lock:
            attempt = self._attempts.get(key)
            if attempt is None:
                return {'phase': 'cancelled'}
            if attempt.label != label:
                raise ReaderError(409, 'identity', 'this renewal belongs to another login')
            if attempt.phase == 'completing':
                return {'phase': 'completing'}  # Closing the surface never interrupts a submitted renewal.
            del self._attempts[key]
        close_error = self._release(attempt.flow)
        return {'phase': 'cancelled', **({'closeError': close_error} if close_error else {})}

    def _discard(self, key, attempt):
        with self._lock:
            if self._attempts.get(key) is attempt:
                del self._attempts[key]

    @staticmethod
    def _release(flow):
        """Close the native handoff; a failure is named by the caller, never silently dropped."""
        if flow is None:
            return None
        try:
            flow.close()
        except Exception as error:  # noqa: BLE001 - the failure is returned by name, not swallowed
            return type(error).__name__
        return None
