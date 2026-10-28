#!/usr/bin/env python3
"""The one program-card text door; ProgramCards owns storage and grammar."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from oc_common import WorkflowyHTTP
from program_cards import ProgramCards, render_note


def parser():
    p = argparse.ArgumentParser(description='Write or open one program’s Purpose, Result and Owed card.')
    p.add_argument('program', help='[ap:CORE] or program root UUID')
    part = p.add_mutually_exclusive_group()
    part.add_argument('--purpose', help='what the program is for and why Dan wants it')
    part.add_argument('--result', help='what came out and what it means for Dan')
    p.add_argument('--owed', action='append', help='repeatable Dan: … / Manager: … item, or none')
    state = p.add_mutually_exclusive_group()
    state.add_argument('--done', dest='state', action='store_const', const='done')
    state.add_argument('--halted', dest='state', action='store_const', const='halted')
    p.add_argument('--by', default=os.environ.get('OC_CARD_BY') or os.environ.get('OPENCODE_SESSION_ID')
                   or os.environ.get('CLAUDE_EXECUTION_ID') or 'oc.sh card', help='writer stamp (default: caller or oc.sh card)')
    p.add_argument('--why', default='revised', help='Purpose revision reason, e.g. steered or discovery')
    p.add_argument('--show', action='store_true', help='print the card after writing, or open/heal it')
    p.add_argument('--json', action='store_true', help='print the shared local projection as JSON')
    return p


# @beacon[
#   id=oc-card@run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one card CLI: replace supplied parts through ProgramCards, with writer/revision stamps and inferred quick state; an open heals from Workflowy and keeps the last local copy readable on read failure.,
# ]
async def run(args):
    cards = ProgramCards()
    writing = any(value is not None for value in (args.purpose, args.result, args.owed))
    if args.state and args.result is None:
        raise ValueError('--done/--halted accompanies --result')
    async with WorkflowyHTTP() as wf:
        if writing:
            card = await cards.write(wf, args.program, by=args.by, purpose=args.purpose,
                                     result=args.result, owed=args.owed, state=args.state, why=args.why)
        else:
            try:
                card = await cards.sync(wf, args.program, source='fresh')
            except Exception as error:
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
            try:
                _, note = await wf.read_note(card['card'])
            except Exception as error:
                print(f'card: live note unavailable; showing local copy: {error}', file=sys.stderr)
                note = render_note(card)
            print(f'📇 Card · {card["title"]} · {card["root"]}\n\n{note}')
        else:
            print(f'📇 Card updated · {card["root"]} · {card["title"]}')
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except Exception as error:
        print(f'card: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
