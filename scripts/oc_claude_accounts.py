#!/usr/bin/env python3
"""Enroll/inspect Claude Max logins; use LABEL for new work without restarting running work."""
import argparse
import json
from claude_headless import accounts
from oc_backend import connect, SeatError


# @beacon[
#   id=opc@claude_accounts_use,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=oc.sh claude_accounts use LABEL chooses only the new-work default through the live host; an explicit control that waits out a host restart (§10.3), with no restart fallback, credential mutation, quota gate or Manager wake. Missing capability reports its one-time activation requirement; status/list stay fast.,
# ]
def use(label):
    """Select a default on the running host; an uncertain reply is observed through status, not retried. An explicit
    control (§10.3), so a host restart is waited out before it: one line at 5 s, then every 30 s."""
    host = connect(require_seats=False, wait=True)   # required control: explicit connect wait (§10.2, §10.3)
    if not host.health.get('default_account_switch'):
        raise RuntimeError('default-only account choice needs one ordinary guarded Claude host restart to activate; '
                           'nothing restarted or switched by this command')
    return host.call('use_account', label=label)


def status():
    """Enrolled identities plus default and live-account observations; no absent host is auto-started. A status read:
    one fast attempt, so it reports UNKNOWN instead of waiting out a restart."""
    result = accounts.status()
    result.update(default_for_new_work=result['active'], running_accounts=[], running_accounts_available=False)
    try:
        host = connect(require_seats=False, wait=False)   # status: one fast attempt, never a wait
        if host.health.get('default_account_switch'):
            result.update(host.call('account_status', wait=False))
            result['active'] = result['default_for_new_work']  # retained CLI compatibility alias
    except SeatError:
        pass  # unavailable live-owner inventory is not an empty fleet claim
    return result


# @beacon[
#   id=opc@claude_accounts_main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=oc.sh claude_accounts enroll/list/status/use: enroll native folders, inspect actual default and live accounts, or choose a new-work default without restarting; never logs out or swaps credentials between accounts.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='verb', required=True)
    enroll = sub.add_parser('enroll')
    enroll.add_argument('label', metavar='LABEL', help='lowercase letters, digits and hyphens; creates ~/.claude-LABEL')
    enroll.add_argument('--email', required=True)
    for name in ('list', 'status'):
        sub.add_parser(name).add_argument('--json', action='store_true')
    choice = sub.add_parser('use', help='use this login for new work only; running processes are untouched')
    choice.add_argument('label', metavar='LABEL')
    choice.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = (accounts.enroll(args.label, args.email) if args.verb == 'enroll' else
                  use(args.label) if args.verb == 'use' else status())
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError, SeatError) as error:
        if args.verb == 'use' and args.json:
            print(json.dumps({'action': 'default_only', 'error': str(error)}))
        else:
            print(str(error))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
