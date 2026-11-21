"""The live host's monthly and annual deadline alarms. Never selects, closes or continues work."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import partial
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

from . import accounts, annual_enrollment


WARNING_STATES = ('expiring', 'end_window', 'expired', 'signed_out')
ANNUAL_KEY_PREFIX = 'annual:'
ANNUAL_WARNING_LEAD = timedelta(days=3)  # Leave margin beyond two days for recurring observations.
CHECK_EVERY = 60  # observation cadence, not a limit on sign-in or any user action
LAUNCHER = Path(__file__).resolve().parents[1] / 'oc.sh'


def annual_warning_at(enrollment):
    """Use only the existing public estimate and its complete revision witness."""
    if enrollment.get('phase') not in ('stored', 'expired') or not enrollment.get('revision'):
        return None
    minted = accounts._expiry(enrollment.get('minted_at'))
    deadline = accounts._expiry(enrollment.get('deadline'))
    if minted is not None and deadline is not None and minted < deadline:
        return deadline - ANNUAL_WARNING_LEAD
    return None


# @beacon[
#   id=opc@claude_annual_warning,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Project a named annual token warning three days before the local estimate. Use only public enrollment metadata and the opaque revision. This is not provider expiry or account qualification.,
# ]
def annual_warning(label, *, now=None):
    """The host alarm and notice recheck share this projection, independent of monthly auth."""
    enrollment = annual_enrollment.status(label)
    warn_at = annual_warning_at(enrollment)
    deadline = accounts._expiry(enrollment['deadline'])
    state, warning = ('not_enrolled' if enrollment['phase'] == 'not_enrolled' else 'unknown'), None
    if warn_at is not None:
        clock = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
        state = 'ready'
        if clock >= warn_at:
            state = 'past_estimate' if clock >= deadline else 'expiring'
            when = (f'estimated annual token deadline {enrollment["deadline"]} has passed' if state == 'past_estimate'
                    else f'annual token needs renewal before the estimated deadline {enrollment["deadline"]}')
            warning = (f'Claude {label}: {when}. In the Manager App, tap Renew annual token for {label}. '
                       f'Steps: {accounts.LOGIN_RUNBOOK}')
    return {'label': label, 'source': 'annual', 'state': state, 'warning': warning,
            'minted_at': enrollment['minted_at'], 'deadline': enrollment['deadline'],
            'revision': enrollment['revision']}


def warning_key(login):
    """Monthly grants, annual revisions and recovery outcomes use distinct delivery keys."""
    if login.get('source') == 'annual':
        return ANNUAL_KEY_PREFIX + login['revision'] if login['state'] in ('expiring', 'past_estimate') else None
    if login['state'] in WARNING_STATES:
        return login.get('expires_at') or 'signed-out'
    return None


def _annual_marker(login, key, prior):
    """Retain the newest known revision even after its predecessor's alert clears."""
    if login['state'] in ('unknown', 'not_enrolled'):
        return None
    witness = {field: login[field] for field in ('revision', 'minted_at', 'deadline')}
    if all(prior.get(field) == value for field, value in witness.items()):
        # Same revision cannot clear its warning, including across a clock correction.
        return prior if prior.get('key') or not key else {**prior, 'key': key}
    if prior.get('revision') == witness['revision']:
        return None  # Contradictory dates for the same revision are not a renewal.
    for field in ('minted_at', 'deadline'):
        old = accounts._expiry(prior.get(field))
        if old is not None and accounts._expiry(witness[field]) <= old:
            return None
    return {**witness, 'key': key}


async def _send_notice(label, key):
    # The launcher supplies the same Workflowy dependencies as an ordinary Manager steer.
    # Only the label and deadline, opaque revision key or retained episode key cross the process boundary.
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
    annual_failure = episode.get('failed_mode') == accounts.ANNUAL_OAUTH
    if episode.get('outcome') == 'resumed':
        destination, resumed = episode.get('destination'), episode.get('resumed_generation')
        if not accounts.valid_label(destination) or type(resumed) is not int or resumed != generation + 1:
            return None
        if annual_failure:
            if episode.get('destination_mode') != accounts.STORED_OAUTH:
                return None
            route = 'the same account' if destination == label else f'the authorized {destination} account'
            outcome = (f'The same conversation resumed using monthly OAuth on {route} '
                       f'(generation {resumed}) and received a reconciliation turn.')
        else:
            outcome = f'Same conversation resumed on {destination} (generation {resumed}) and received a reconciliation turn.'
    elif episode.get('outcome') == 'no_peer':
        outcome = ('Not resumed: neither this account nor an authorized peer had usable monthly OAuth.'
                   if annual_failure else 'Not resumed: no healthy authorized peer was available.')
    elif episode.get('outcome') == 'failed':
        outcome = 'Automatic resume or its reconciliation did not complete. Inspect the exact recovery receipt.'
    else:
        return None
    title = 'CLAUDE ANNUAL AUTH FAILURE' if annual_failure else 'CLAUDE LOGIN EXPIRY'
    failure = (f'The annual Claude credential for {label} failed authentication'
               if annual_failure else f'The {label} login expired')
    return (f'{title} — automated outcome, not a new instruction from Dan.\n\n'
            f'{failure} for {eid}, generation {generation}. {outcome} '
            'No original input was replayed and the new-work default was not changed. '
            'Other affected conversations have their own recovery receipts. '
            'Please pass this to Dan; renewal steps: [ap:MKM0TW].')


# @beacon[
#   id=opc@ClaudeLoginWarnings,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Observe monthly sign-in and estimated annual token deadlines off the host loop. Keep independent delivery markers for each label and source. Only newer named annual evidence can supersede a retained revision. Reuse the topmost popup and Manager on duty route without process or selector effects.,
# ]
class LoginWarnings:
    """One recurring observer and two existing delivery channels for both deadline sources."""

    def __init__(self, root, *, read=None, show=None, notify=_send_notice):
        self.path = Path(root) / 'login-warnings.json'
        self.read = partial(accounts.login_statuses, include_annual=True) if read is None else read
        self.show, self.notify = show, notify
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
                label = login['label']
                if not accounts.valid_label(label):
                    continue
                key = warning_key(login)
                annual = login.get('source') == 'annual'
                slot = ANNUAL_KEY_PREFIX + label if annual else label
                saved = self.retained.get(slot)
                prior = saved if isinstance(saved, dict) else {}
                if annual:
                    marker = _annual_marker(login, key, prior)
                    if marker is None:
                        continue
                    if marker is not prior:
                        self.retained[slot] = prior = marker
                        save()
                    if not key:
                        continue
                elif not key:
                    if prior and login['state'] == 'ready' and prior.get('key') != login['expires_at']:
                        self.retained.pop(label, None)
                        save()
                    continue
                elif prior.get('key') != key:
                    prior = self.retained[slot] = {'key': key}
                if not prior.get('popup_started'):
                    try:
                        title = 'Claude annual token needs renewal' if annual else 'Claude login needs renewal'
                        (self.show or popup)(title, login['warning'])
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
