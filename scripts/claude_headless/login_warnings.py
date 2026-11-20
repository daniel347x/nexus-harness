"""The live host's sign-in deadline alarms. Never selects, closes or continues work."""
import asyncio
from pathlib import Path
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
    # Only label and deadline cross the process boundary; the child rechecks the warning.
    child = await asyncio.create_subprocess_exec(
        'bash', str(LAUNCHER), 'claude_accounts', '_expiry-notice', label, key,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return await child.wait() == 0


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
