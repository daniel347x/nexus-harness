#!/usr/bin/env python3
"""Enroll, inspect or renew Claude Max logins and capture annual setup tokens by registered label."""
import argparse
import asyncio
import getpass
import json
import sys
import time
import warnings
from claude_headless import accounts
from oc_backend import connect, host_socket, SeatError

# The live-owner part of `status` is an observation: a host that is restarting or busy and answers
# slower than this reports the running accounts as unavailable instead of stalling the whole read
# (the Manager App's account status gives the command 20 s before every login reads as unknown).
HOST_STATUS_BUDGET = 5.0


class _HostObservation:
    """One read-only host lap with a single shared reply deadline; an unanswered call becomes a SeatError."""

    def __init__(self, budget):
        from claude_headless.client import Client
        self.client, self.deadline = Client(host_socket()), time.monotonic() + budget

    def call(self, method, **params):
        return self.client.request(method, deadline=self.deadline, **params)


# @beacon[
#   id=opc@claude_accounts_use,
#   slice_labels=opc-basic,opc-claude-seats,opc-provider-billing,
#   kind=ast,
#   comment=oc.sh claude_accounts use LABEL chooses only the new-work default through the live host; an explicit control that waits out a host restart, with no restart fallback, credential mutation, quota gate or Manager wake. Missing capability reports its one-time activation requirement; status/list stay fast.,
# ]
def use(label):
    """Select a default on the running host; an uncertain reply is observed through status, not retried. An explicit
    control (§10.3), so a host restart is waited out before it: one line at 5 s, then every 30 s."""
    host = connect(require_seats=False, wait=True)   # required control: explicit connect wait (§10.2, §10.3)
    if not host.health.get('default_account_switch'):
        raise RuntimeError('default-only account choice needs one ordinary guarded Claude host restart to activate; '
                           'nothing restarted or switched by this command')
    return host.call('use_account', label=label)


# @beacon[
#   id=opc@claude_accounts_status,
#   slice_labels=opc-provider-billing,opc-claude-seats,
#   kind=ast,
#   comment=Read enrolled Claude identities via accounts.status(), attempt one bounded non-waiting host account_status RPC for running_accounts (swallowing SeatError), and attach local annual_enrollment.status metadata per label.,
# ]
def status():
    """Enrolled identities plus default and live-account observations; no absent host is auto-started. A status read:
    one fast attempt, so it reports UNKNOWN instead of waiting out a restart, and a host that does not answer
    within HOST_STATUS_BUDGET is unavailable, not a stall. Annual enrollment is a separate local metadata read,
    not an auth or account-identity verdict."""
    from claude_headless.annual_enrollment import status as annual_status

    result = accounts.status()
    result.update(default_for_new_work=result['active'], running_accounts=[], running_accounts_available=False)
    try:
        # status: one fast attempt, never a wait, and one bounded reply deadline for health and account_status
        host = connect(require_seats=False, wait=False, client=_HostObservation(HOST_STATUS_BUDGET))
        if host.health.get('default_account_switch'):
            result.update(host.call('account_status', wait=False))
            result['active'] = result['default_for_new_work']  # retained CLI compatibility alias
    except SeatError:
        pass  # unavailable live-owner inventory is not an empty fleet claim
    for row in result['accounts']:
        if accounts.valid_label(row.get('label')):
            row['annual_enrollment'] = annual_status(row['label'])
    return result


def _paste_code(url):
    print(f'Open this link in the browser signed into the intended Claude account:\n{url}', flush=True)
    prompt = 'Paste the code#state here and press Enter: '
    if sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            try:
                return getpass.getpass(prompt)
            except getpass.GetPassWarning:
                raise ValueError('This terminal could not hide the paste; run the command in a WSL terminal.') from None
    print(prompt, end='', file=sys.stderr, flush=True)
    return sys.stdin.readline().rstrip('\r\n')


# @beacon[
#   id=opc@claude_account_expiry_notice,
#   slice_labels=opc-claude-seats,opc-claude-restart,
#   kind=ast,
#   comment=Recheck the monthly deadline or named annual revision before sending a distinct warning through the existing Manager on duty or inbox route. Retained recovery outcomes use the same route and alone decline to reopen an ended recipient.,
# ]
async def _expiry_notice(label, key):
    """Route source-specific deadline warnings and retained recovery outcomes in the monitor's voice."""
    from claude_headless.login_warnings import ANNUAL_KEY_PREFIX, annual_warning, recovery_notice_text, warning_key
    from oc_steer import build_parser, run_manager

    recovery = key.startswith('login-expiry:')
    if recovery:
        text = recovery_notice_text(label, key)
        if text is None:
            return 1
    else:
        if key.startswith(ANNUAL_KEY_PREFIX):
            if not accounts.valid_label(label):
                return 1
            login = annual_warning(label)
            if warning_key(login) != key:
                return 1  # A nonmatching observation is not delivery of this revision.
            heading = 'CLAUDE ANNUAL TOKEN WARNING'
        else:
            login = next((row for row in accounts.login_statuses() if row['label'] == label), {})
            if not login:
                return 1  # a missing reading is not proof that the warning cleared
            if warning_key(login) != key:
                return 1 if login['state'] == 'unknown' else 0
            heading = 'CLAUDE LOGIN WARNING'
        text = (f'{heading} — message for Dan, not a ruling or a usage-limit switch.\n\n'
                f"{login['warning']} ([ap:MKM0TW])\n\nPlease pass this to Dan. Renewal needs his browser approval. "
                'No running sessions were stopped or moved.')
    args = build_parser().parse_args(['--manager', '--queue', '--asks', '--file', '-'])
    if recovery:
        args.live_recipient_only = True  # this notice cannot reopen a different conversation
    return await run_manager(args, text, args.manager, who={'kind': 'session', 'label': 'Claude login monitor'})


def format_status(result):
    """Compact human/agent status table; full objects remain under --json."""
    default = result.get('default_for_new_work') or result.get('active')
    default_label = default.get('label') if isinstance(default, dict) else (str(default) if default else 'none')
    epoch = default.get('epoch') if isinstance(default, dict) else None
    epoch_text = f" (epoch {epoch})" if epoch is not None else ''
    running_by_label = {}
    if result.get('running_accounts_available'):
        running_rows = result.get('running_accounts') or []
        parts = []
        for r in running_rows:
            lbl = r.get('label') or r.get('identity') or '?'
            cnt = r.get('count')
            running_by_label[lbl] = running_by_label.get(lbl, 0) + (cnt if isinstance(cnt, int) else 0)
            parts.append(f"{lbl} ({cnt})" if cnt is not None else str(lbl))
        running_text = ', '.join(parts) if parts else 'none'
    else:
        running_text = 'unavailable'
    lines = [f"Claude accounts · default for new work: {default_label}{epoch_text} · running: {running_text}"]
    accounts_list = result.get('accounts') or []
    if not accounts_list:
        lines.append('  (no enrolled accounts)')
        return '\n'.join(lines)
    for row in accounts_list:
        label = str(row.get('label') or '?')
        mark = '*' if label == default_label else ' '
        email = row.get('email') or '—'
        login = row.get('login') or {}
        auth = row.get('auth') or {}
        state = login.get('state') or ('ready' if auth.get('loggedIn') is True else
                                       'signed_out' if auth.get('loggedIn') is False else 'unknown')
        cutoff = str(login.get('window_start_at') or login.get('expires_at') or '')[:10]
        login_text = f"login {state} (cutoff {cutoff})" if cutoff else f"login {state}"
        annual = row.get('annual_enrollment') or {}
        phase = annual.get('phase')
        deadline = str(annual.get('deadline') or '')[:10]
        annual_text = (f"annual {phase} (→{deadline})" if (phase and deadline) else
                       f"annual {phase}" if phase else 'annual none')
        run_cnt = running_by_label.get(label)
        run_text = f" · {run_cnt} running" if run_cnt else ''
        lines.append(f"{mark} {label:<10} {email:<26} · {login_text} · {annual_text}{run_text}")
        if login.get('warning'):
            lines.append(f"  ⚠️ {login['warning']}")
        if annual.get('warning'):
            lines.append(f"  ⚠️ {annual['warning']}")
    return '\n'.join(lines)


# @beacon[
#   id=opc@claude_accounts_main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=oc.sh claude_accounts enroll/list/status/login/setup-token/use: print a compact text table by default for status/list (default for new work, running account counts or honest unavailable, monthly cutoff and annual status, plus any actionable warnings) and full JSON under --json; renew a monthly folder or capture one annual token by private native paste, or select a default for new work. Annual capture does not select or activate the token.,
# ]
def main(argv=None):
    """Dispatch the account commands and reuse the hidden terminal paste for both native flows."""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 3 and argv[0] == '_expiry-notice':
        return asyncio.run(_expiry_notice(*argv[1:]))
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='verb', required=True)
    enroll = sub.add_parser('enroll')
    enroll.add_argument('label', metavar='LABEL', help='lowercase letters, digits and hyphens; creates ~/.claude-LABEL')
    enroll.add_argument('--email', required=True)
    for name in ('list', 'status'):
        sub.add_parser(name).add_argument('--json', action='store_true')
    login = sub.add_parser('login', help='renew this enrolled login through the browser, without switching')
    login.add_argument('label', metavar='LABEL')
    annual = sub.add_parser('setup-token', help='store an annual token for this label without activating it')
    annual.add_argument('label', metavar='LABEL')
    choice = sub.add_parser('use', help='use this login for new work only; running processes are untouched')
    choice.add_argument('label', metavar='LABEL')
    choice.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.verb == 'login':
            from claude_headless.login_flow import renew_login
            reading = renew_login(args.label, _paste_code)
            if reading['warning']:
                print(reading['warning'], file=sys.stderr)
            return 0
        if args.verb == 'setup-token':
            from claude_headless.annual_enrollment import start
            with start(args.label) as flow:
                view = flow.result()
                if view['phase'] == 'awaiting_code':
                    try:
                        code = _paste_code(view['authorization_url'])
                    except EOFError:
                        code = ''
                    view = flow.paste(code)
                if view['phase'] == 'stored':
                    return 0
            print('Annual enrollment not confirmed. Check claude_accounts status before starting again.',
                  file=sys.stderr)
            return 1
        result = (accounts.enroll(args.label, args.email) if args.verb == 'enroll' else
                  use(args.label) if args.verb == 'use' else status())
        if args.verb in ('list', 'status') and not args.json:
            print(format_status(result))
        else:
            print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError, SeatError) as error:
        if args.verb == 'use' and args.json:
            print(json.dumps({'action': 'default_only', 'error': str(error)}))
        else:
            print(str(error))
        return 1
    except KeyboardInterrupt:
        if args.verb not in ('login', 'setup-token'):
            raise
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
