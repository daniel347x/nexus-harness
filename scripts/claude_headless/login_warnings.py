"""The live host's sign-in deadline alarms. Never selects, closes or continues work."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import subprocess

from . import accounts


WARNING_STATES = ('expiring', 'end_window', 'expired', 'signed_out')
CHECK_EVERY = 60  # observation cadence, not a limit on sign-in or any user action
LAUNCHER = Path(__file__).resolve().parents[1] / 'oc.sh'


def warning_key(login):
    if login['state'] in WARNING_STATES:
        return login.get('expires_at') or 'signed-out'
    return None


async def _send_notice(label, key):
    # The launcher supplies the same Workflowy dependencies as an ordinary Manager steer.
    # Only the label and deadline or retained episode key cross the process boundary.
    child = await asyncio.create_subprocess_exec(
        'bash', str(LAUNCHER), 'claude_accounts', '_expiry-notice', label, key,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return await child.wait() == 0


def recovery_notice_text(label, key):
    """Read one committed outcome and compose from its typed fields, never provider output."""
    if not accounts.valid_label(label) or not re.fullmatch(r'login-expiry:[0-9a-f]{64}', key):
        return None
    path = accounts.selector_path().parent / 'claude-headless' / 'host.sqlite3'
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)) as con:
            row = con.execute("SELECT body FROM quota_checks WHERE sid='' AND rid=?", (key,)).fetchone()
        episode = json.loads(row[0]) if row else {}
        eid, generation = episode.get('execution_id'), episode.get('generation')
        if (episode.get('kind') != 'login_expiry' or episode.get('status') != 'submitting'
                or episode.get('account') != {'label': label} or not isinstance(eid, str)
                or not re.fullmatch(r'cc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', eid)
                or type(generation) is not int or generation < 1):
            return None
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        return None
    if episode.get('outcome') == 'resumed':
        destination, resumed = episode.get('destination'), episode.get('resumed_generation')
        if not accounts.valid_label(destination) or type(resumed) is not int or resumed != generation + 1:
            return None
        outcome = f'Same conversation resumed on {destination} (generation {resumed}) and received a reconciliation turn.'
    elif episode.get('outcome') == 'no_peer':
        outcome = 'Not resumed: no healthy authorized peer was available.'
    elif episode.get('outcome') == 'failed':
        outcome = 'Automatic resume or its reconciliation did not complete. Inspect the exact recovery receipt.'
    else:
        return None
    return ('CLAUDE LOGIN EXPIRY — automated outcome, not a new instruction from Dan.\n\n'
            f'The {label} login expired for {eid}, generation {generation}. {outcome} '
            'No original input was replayed and the new-work default was not changed. '
            'Other affected conversations have their own recovery receipts. '
            'Please pass this to Dan; renewal steps: [ap:MKM0TW].')


# @beacon[
#   id=opc@ClaudeLoginWarnings,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Observe native sign-in deadlines off the live host's main loop. Keep a restart-stable delivery marker per label and cutoff for the existing topmost Windows popup and Manager-on-duty route. The current warning is independent of delivery or dismissal; no account selection or process effects.,
# ]
class LoginWarnings:
    def __init__(self, root, *, read=accounts.login_statuses, show=None, notify=_send_notice):
        self.path = Path(root) / 'login-warnings.json'
        self.read, self.show, self.notify = read, show, notify
        self.next_check, self.task = 0, None
        try:
            saved = accounts._read(self.path)
        except (OSError, ValueError):
            saved = {}
        self.retained = saved if isinstance(saved, dict) else {}

    def tick(self, now):
        if now >= self.next_check and (self.task is None or self.task.done()):
            self.next_check = now + CHECK_EVERY
            self.task = asyncio.create_task(self.observe(now))

    async def observe(self, now):
        from oc_restart import popup

        pending = []

        def save():
            try:
                accounts._write(self.path, self.retained)
            except OSError:
                pass  # Persist if possible; a diagnostic write must not suppress warnings.

        async def send(label, key, entry):
            try:
                accepted = await self.notify(label, key)
            except (OSError, ValueError, subprocess.SubprocessError):
                return  # may be retried on the next observation, independently of other logins
            if accepted:
                entry['notice_admitted'] = True
                save()

        try:
            statuses = await asyncio.to_thread(self.read, now=now)
            for login in statuses:
                label, key = login['label'], warning_key(login)
                if not accounts.valid_label(label):
                    continue
                saved = self.retained.get(label)
                prior = saved if isinstance(saved, dict) else {}
                if not key:
                    if prior and login['state'] == 'ready' and prior.get('key') != login['expires_at']:
                        self.retained.pop(label, None)
                        save()
                    continue
                if prior.get('key') != key:
                    prior = self.retained[label] = {'key': key}
                if not prior.get('popup_started'):
                    try:
                        (self.show or popup)('Claude login needs renewal', login['warning'])
                    except OSError:
                        pass  # on a host without Windows the Manager channel still works
                    else:
                        prior['popup_started'] = True
                        save()
                if not prior.get('notice_admitted'):
                    pending.append((label, key, prior))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # A failed observation cannot affect the fleet.
        await asyncio.gather(*(send(*item) for item in pending))
