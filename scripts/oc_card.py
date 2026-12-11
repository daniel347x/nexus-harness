#!/usr/bin/env python3
"""The one program-card text door; ProgramCards owns storage and grammar."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import os
import re
import shlex
import sys
import time

from oc_common import WorkflowyHTTP, prose_flag
from program_cards import ProgramCards, render_note, replace_parts
from workflowy_invocation import tool_error_code


def default_writer():
    # Reuse the launcher's nearest-runtime caller rule when both ids were inherited.
    from oc_launch import launched_by
    return os.environ.get('OC_CARD_BY') or launched_by() or 'oc.sh card'


def validate_birth(purpose, owed=None, *, by='launcher'):
    """Use the grammar owner's checks before a launch's first side effect."""
    if purpose is None:
        raise ValueError('--purpose is required at program birth')
    return replace_parts({}, by=by, at=time.time(), purpose=purpose, owed=owed)


async def write_birth(wf, root, *, purpose, owed=None, by='launcher', kind=None):
    """One best-effort birth write; an unknown write requires read-back, not a blind repair command."""
    try:
        return await ProgramCards().write(wf, root, by=by, purpose=purpose, owed=owed, kind=kind)
    except Exception as error:
        if tool_error_code(error) in ('upstream_outcome_unknown', 'invocation_key_conflict'):
            print(f'⚠️ program {root} card outcome: {error}\n   Read back the card before retrying its write.', flush=True)
            return None
        repair = ['oc.sh', 'card', root, '--purpose', purpose, '--by', by]
        for item in ([owed] if isinstance(owed, str) else owed or []):
            repair += ['--owed', item]
        print(f'⚠️ program {root} card write failed: {error}\n   Repair: {shlex.join(repair)}', flush=True)
        return None


def resume_card(root, *, halted_only=False):
    """Lifecycle stamp through the store; a delivery is never undone by a cache failure."""
    try:
        return ProgramCards().resume(root, halted_only=halted_only)
    except Exception as error:
        print(f'⚠️ program {root} resume stamp failed: {error}', flush=True)
        return None


def parser():
    p = argparse.ArgumentParser(description='Write or open one program’s Purpose, Progress, Result, Seal request and '
                                            'Owed card.',
                                epilog='Every prose flag also takes --X-file PATH, or - for stdin: give long text, '
                                       '$ signs, backticks and quotes from a file or a quoted heredoc.')
    p.add_argument('program', help='[ap:CORE] or program root UUID')
    part = p.add_mutually_exclusive_group()
    prose_flag(p, '--purpose', group=part, help='what the program is for and why Dan wants it')
    prose_flag(p, '--result', group=part, help='what came out and what it means for Dan')
    prose_flag(p, '--progress', help="how far along the program is, its Conductor's rough estimate: start with a "
               "percentage when one number fits (~40%%, ~40%% · Leg 3 of 5), else one short sentence")
    prose_flag(p, '--owed', action='append', help='repeatable Dan: … / Manager: … item, or none')
    prose_flag(p, '--seal-request', metavar='WHY',
               help="the program's typed request that the Manager seal it, why in a line (the card's Seal part; "
                    "never an Owed line), or none to withdraw it; a seal fulfils it, nothing more is written")
    report = p.add_mutually_exclusive_group()
    report.add_argument('--report', metavar='"[ap:ID]"',
                        help="with --result: this stop's HTML report, on this card (landed, or being written); "
                             "the Result ends with its line")
    prose_flag(p, '--no-report', group=report, metavar='WHY',
               help='with --result: why this stop has no HTML report, in a line (shown on the card)')
    state = p.add_mutually_exclusive_group()
    state.add_argument('--done', dest='state', action='store_const', const='done')
    state.add_argument('--halted', dest='state', action='store_const', const='halted')
    state.add_argument('--running', dest='state', action='store_const', const='running')
    p.add_argument('--pin', action='append', metavar='HANDLE',
                   help='with --halted, repeatable: pin the halt record, its page for the human and every page the '
                        'program writes when it resumes (MasterSpec §8.2)')
    p.add_argument('--by', default=default_writer(), help='writer stamp (default: caller or oc.sh card)')
    prose_flag(p, '--why', default='revised', help='Purpose revision reason, e.g. steered or discovery')
    p.add_argument('--show', action='store_true', help='print the card after writing, or open/heal it')
    p.add_argument('--json', action='store_true', help='print the shared local projection as JSON')
    return p


# @beacon[
#   id=oc-card@wait,
#   slice_labels=opc-basic,opc-desk-delivery,opc-cards-reports,
#   kind=ast,
#   comment=`oc.sh card wait "<program>" --until <ISO-UTC> --why-file F | --clear`: the program's one-shot scheduled wait, dispatched before the card parser and always through ProgramCards.typed_wait, whose ONE atomic ("prog","msg") transaction writes the wait and its prog-wait wake (no card flock, no JSON write). A mailbox that is not live (MailNotLive) or an unmigrated store (ProgNotMigrated) fails closed with exit 75 and nothing written.,
# ]
def wait_parser():
    """`oc.sh card wait` — the typed one-shot scheduled wait, separate from the card's prose parts."""
    p = argparse.ArgumentParser(prog='oc.sh card wait',
                                description='Schedule, or clear, a program’s one-shot scheduled wait.')
    p.add_argument('program', help='[ap:CORE] or program root UUID')
    part = p.add_mutually_exclusive_group(required=True)
    part.add_argument('--until', metavar='ISO-UTC',
                      help='when the wait is due, ISO-8601 UTC (e.g. 2027-01-15T09:00:00Z)')
    part.add_argument('--clear', action='store_true',
                      help='clear every active scheduled wait and withdraw its pending wake')
    prose_flag(p, '--why', help='why the wait exists, in a line')
    p.add_argument('--by', default=default_writer(), help='writer stamp (default: caller or oc.sh card)')
    p.add_argument('--json', action='store_true', help='print the shared local projection as JSON')
    return p


def run_wait(argv):
    """`oc.sh card wait`: ProgramCards.typed_wait owns the one atomic ("prog","msg") wait-and-wake transaction."""
    from engine.msg import MailNotLive
    from engine.store import ProgNotMigrated
    args = wait_parser().parse_args(argv)
    until = None
    if args.until is not None:
        try:
            until = datetime.fromisoformat(args.until.replace('Z', '+00:00')).timestamp()
        except ValueError as error:
            print(f'card wait: --until is not ISO-8601 UTC ({error})', file=sys.stderr)
            return 2
    try:
        card = ProgramCards().typed_wait(args.program, wait_kind='scheduled_event', until=until,
                                         reason=args.why, clear=args.clear, by=args.by)
    except (MailNotLive, ProgNotMigrated) as error:
        print(f'card wait: {error}', file=sys.stderr)
        return 75
    except Exception as error:
        print(f'card wait: {error}', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0
    waits = [w for w in (card.get('waits') or []) if isinstance(w, dict)
             and w.get('wait_kind') == 'scheduled_event' and w.get('ended') is None]
    print(f'⏳ card wait · {card.get("root") or args.program} · '
          + (f'{len(waits)} scheduled wait(s) active' if waits else 'no scheduled wait'))
    return 0


# @beacon[
#   id=oc-card@require_hold,
#   slice_labels=opc-addressing,opc-engine,
#   kind=ast,
#   comment=The program-card write fence: a card named by an AP, or resolved from the local card when the handle is a UUID, is checked through conductor_fence.require_conductor_hold before any card or pin write. A handle that names no program scope passes, as does every non-Conductor caller.,
# ]
def require_hold(handle: str) -> None:
    """Refuse a retired Conductor's card or pin write; a handle naming no program scope passes."""
    scope = str(handle or "").strip()
    if not re.fullmatch(r"\[?ap:[A-Za-z0-9]+\]?", scope, re.I):
        try:
            scope = str((ProgramCards().load(handle) or {}).get("root") or "")
        except Exception:  # noqa: BLE001 — an unknown local card names no program scope
            scope = ""
    if not scope:
        return
    from conductor_fence import require_conductor_hold
    require_conductor_hold(scope)


# @beacon[
#   id=oc-card@run,
#   slice_labels=opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=The one card CLI: replace parts through ProgramCards using keyed Workflowy writes; retry a failed local projection through read-only sync, never the write. An open retains the local fallback. A Conductor that no longer holds the card's program is refused before the first card or pin write. --halted --pin pins the pages the program writes when it resumes (§8.2) after the card is written; a daemon without node.pin, or a failed pin, costs one line, never the card or the exit code. --progress writes the Conductor's one-line rough progress, alone or beside another part, and says when an unchanged line wrote nothing. --seal-request "why" writes the typed Seal part (the program's request that the Manager seal it, R8 of R8L9XH; none withdraws it), alone or beside another part; it is never an Owed line. --report / --no-report (one, only with --result) end the Result with its HTML report's line; with the done rule on, a done Result with neither is refused with the teaching message and nothing is written. Every prose flag also takes a --X-file PATH (or - for stdin), read literally. No flag adds a Reports line: that part is oc.sh html's. The wait subcommand (oc.sh card wait) is oc-card@wait: its own parser, typed_wait's ONE atomic ("prog","msg") wait-and-wake transaction, zero card flock, and MailNotLive/ProgNotMigrated exit 75.,

# ]
async def run(args):
    cards = ProgramCards()
    writing = any(value is not None for value in (args.purpose, args.progress, args.result, args.owed,
                                                  args.seal_request))
    if writing or args.pin:
        require_hold(args.program)   # before the card write and before any halt pin
    if args.state and args.result is None:
        raise ValueError('--done/--halted accompanies --result')
    if (args.report is not None or args.no_report is not None) and args.result is None:
        raise ValueError('--report and --no-report accompany --result')
    if args.pin and args.state != 'halted':
        raise ValueError('--pin accompanies --halted')
    note, pinned = None, None
    try:
        async with WorkflowyHTTP() as wf:
            if writing:
                started = time.time()
                try:
                    card = await cards.write(wf, args.program, by=args.by, purpose=args.purpose,
                                             progress=args.progress, result=args.result, owed=args.owed,
                                             state=args.state, why=args.why, report=args.report,
                                             no_report=args.no_report, seal_request=args.seal_request)
                except OSError:
                    # An acknowledged Workflowy write is not the Library publish.
                    # Heal that projection on its own; never repeat cards.write.
                    card = await cards.sync(wf, args.program, source='sync')
                    if card is None:
                        raise
                if args.pin:
                    from oc_freeze import mark_quietly
                    _reply, missing = await mark_quietly(
                        wf, 'pin', args.pin, reason='halted: written when the program resumes', by=args.by)
                    pinned = missing or f'📌 pinned for the resume: {", ".join(args.pin)}'
            else:
                card = await cards.sync(wf, args.program, source='fresh')
            if card and not args.json and (args.show or not writing):
                try:
                    _, note = await wf.read_note(card['card'])
                except Exception as error:
                    print(f'card: live note unavailable; showing local copy: {error}', file=sys.stderr)
    except Exception as error:
        if writing:
            raise
        try:
            card = cards.load(args.program)
        except ValueError:
            card = None
        if card is None:
            raise
        print(f'card: fresh read failed; showing local copy: {error}', file=sys.stderr)
    if card is None:
        print(f'No card for {args.program}; write --purpose to create it.', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(card, ensure_ascii=False, indent=2))
    elif args.show or not writing:
        print(f'📇 Card · {card["title"]} · {card["root"]}\n\n{note or render_note(card)}')
    else:
        unchanged = (args.progress is not None and args.purpose is None and args.result is None and args.owed is None
                     and args.seal_request is None and (card.get('progress') or {}).get('at', started) < started)
        label = 'Progress unchanged' if unchanged else 'Card updated'
        print(f'📇 {label} · {card["root"]} · {card["title"]}')
    if pinned:
        print(pinned, file=sys.stderr if args.json else sys.stdout)
    return 0


def main(argv=None):
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == 'wait':
        return run_wait(args_list[1:])      # the one-shot scheduled wait: its own parser, never a card part

    args = parser().parse_args(args_list)
    try:
        return asyncio.run(run(args))
    except Exception as error:
        print(f'card: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
