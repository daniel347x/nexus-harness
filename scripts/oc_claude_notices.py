#!/usr/bin/env python3
"""Inspect or defer/cancel ONE independent Claude recovery-notice episode.

oc.sh claude_notices list [--all] [--json]
oc.sh claude_notices defer EXACT_EPISODE [--authority TEXT] [--json]
oc.sh claude_notices cancel EXACT_EPISODE [--authority TEXT] [--json]

Every --authority also takes --authority-file FILE ('-' is stdin): use it, or a quoted heredoc, for long
prose and for any text holding $, a backtick or a quote.

No session/task stop, account change, Send or alarm re-arm. A retained admitted input remains
admitted even when its alarm is deferred.
"""
import argparse
import json
import os

from claude_headless.client import Client, required_call
from oc_common import cap_line, prose_flag

_TERMINAL_STATUSES = frozenset({'sent', 'submitted'})
_CONTROLLED_STATUSES = frozenset({'deferred_by_operator', 'cancelled_by_operator'})
_SETTLED_DELIVERY = frozenset({None, 'sent', 'submitted', 'not_admitted',
                               'deferred_by_operator', 'cancelled_by_operator'})


def is_active_episode(row):
    """True for pending/armed/in-flight notice episodes; False for historical sent/controlled/unscheduled rows."""
    status = row.get('status')
    if status in _TERMINAL_STATUSES:
        return False
    if status in _CONTROLLED_STATUSES:
        receipt = row.get('receipt') or {}
        admitted = row.get('send_admitted') or bool(receipt)
        delivery = row.get('delivery_status') or receipt.get('status') or row.get('receipt_status')
        return bool(admitted and delivery not in _SETTLED_DELIVERY)
    if status == 'pending_switch' and row.get('due_at') is None:
        return False
    return True


def describe_episode(row):
    controlled = row.get('status') in ('deferred_by_operator', 'cancelled_by_operator')
    receipt = row.get('receipt') or {}
    admitted = row.get('send_admitted') or bool(receipt)
    status = row.get('status', 'unknown')
    deadline = 'NOT ARMED' if controlled else 'due_at=' + str(row.get('due_at'))
    delivery = ('; exact Send already admitted (' + str(row.get('delivery_status') or receipt.get('status') or
                 row.get('receipt_status') or 'pending') + '), never replayed') if admitted else ''
    return f"{row.get('episode_id')}: {status}; {deadline}; message={row.get('message_uuid')}{delivery}"


# @beacon[
#   id=opc@claude_notice_control,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Operator CLI inspects or durably defers/cancels one exact independent recovery episode; list prints only pending/armed episodes by default plus a shared cap_line for historical ones (--all lists every episode, --json keeps the full JSON array); controls wait out a host restart (§10.3) while list stays fast; displays not-armed versus admitted receipts honestly and never stops sessions or rearms another episode.,
# ]
def main(argv=None, *, client=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('list', 'defer', 'cancel'))
    parser.add_argument('episode', nargs='?')
    prose_flag(parser, '--authority', default=None, help='who defers or cancels it, and where it was said')
    parser.add_argument('--all', action='store_true', help='with list: include historical episodes')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if (args.action == 'list') != (args.episode is None):
        parser.error('defer/cancel require one exact episode; list takes none')
    client = client or (Client(os.environ['OC_CLAUDE_HOST_SOCKET']) if os.environ.get('OC_CLAUDE_HOST_SOCKET') else Client())
    try:
        if args.action == 'list':
            rows = client.call('quota_checks')          # a status read: one fast attempt
            answer = rows
        else:                                            # an explicit control (§10.3): a restart is waited out first
            answer = required_call(client, 'quota_check_control', episode=args.episode, action=args.action,
                                   authority=args.authority or f'operator CLI: {args.action} episode {args.episode}')
            rows = [answer.get('display') or answer.get('record') or answer]
        if args.json:
            print(json.dumps(answer, ensure_ascii=False, indent=2))
        elif args.action == 'list' and not args.all:
            active = [row for row in rows if is_active_episode(row)]
            historical = len(rows) - len(active)
            lines = [describe_episode(row) for row in active]
            if not lines:
                lines.append('No pending or armed recovery-notice episodes.' if historical else
                             'No recovery-notice episodes.')
            if historical:
                lines.append(cap_line(historical, flag='--all', noun='historical'))
            print('\n'.join(lines))
        else:
            print('\n'.join(describe_episode(row) for row in rows) or 'No recovery-notice episodes.')
        return 0
    except (ValueError, RuntimeError, OSError) as error:
        print(f'Notice control failed: {error}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
