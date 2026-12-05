#!/usr/bin/env python3
"""The agent's twin of the favorite-cards popup, using its API and shared owners."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from oc_common import WorkflowyHTTP
from oc_pins import SessionPins
from program_cards import ProgramCards, GROUPS, GROUP_TITLES, core_of, group, pauses
import oc_seal_ledger


PANE = 'http://127.0.0.1:9911'
SYNC_SECONDS = 15.0  # setup/cleanup allowance; add one second per requested card, no count cap


def pane_cards():
    with urllib.request.urlopen(PANE + '/api/program-cards', timeout=1.0) as response:
        data = json.load(response)
    if not isinstance(data, dict) or data.get('schemaVersion') != 1 or not isinstance(data.get('groups'), list):
        raise ValueError('program-cards API unavailable')
    if {g['key'] for g in data['groups']} != set(GROUPS):
        raise ValueError('program-cards API groups unavailable')
    return data


async def sync_cards(cores):
    """Called only in the throwaway observer; the store prevents older overwrite."""
    cards, notes = ProgramCards(), []
    async with WorkflowyHTTP() as wf:
        for core in cores:
            try:
                await cards.sync(wf, f'[ap:{core}]')
            except Exception as error:
                notes.append(f'{core}: {error}')
    return notes


async def sync_bounded(cores):
    if not cores:
        return []
    # As in oc_view.read_program_records_bounded: kill a stalled read process,
    # not a live agent; MCP cleanup can outlive asyncio cancellation.
    code = ('import asyncio,json,sys; from oc_starred import sync_cards; '
            'print(json.dumps(asyncio.run(sync_cards(json.loads(sys.argv[1])))))')
    budget = SYNC_SECONDS + len(cores)
    try:
        child = await asyncio.to_thread(subprocess.run, [sys.executable, '-c', code, json.dumps(cores)],
                                        cwd=str(Path(__file__).resolve().parent), capture_output=True,
                                        text=True, encoding='utf-8', timeout=budget, check=True)
        return json.loads(child.stdout)
    except subprocess.TimeoutExpired:
        return [f'card sync exceeded {budget:g}s; last usable local copies retained']
    except Exception as error:
        return [f'card sync unavailable/deadline exceeded; last usable local copies retained: {error}']


async def fallback_cards(pins):
    """Active stars in original timestamp/key order, with boom liveness; never infer death from age."""
    from oc_running import run_running
    from oc_view import PROGRAM_HEADER_RE
    from engine.meta import rules
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            status = await run_running(no_workflowy=True, verify_programs=False)
    except Exception as error:
        status = 2
        print(f'starred: liveness unavailable: {error}', file=sys.stderr)
    active = {match.group(1) for line in buffer.getvalue().splitlines()
              if (match := PROGRAM_HEADER_RE.match(line))}
    cards, seals = ProgramCards(), oc_seal_ledger.read()
    # Program Core's pause for the starred programs it reads paused (one index read, on a thread: its reads may run
    # loops of their own): a paused program is in Paused, and --clear (only forgettable) leaves its star alone
    paused = await asyncio.to_thread(pauses, [key.split(':', 1)[1] for key in pins if key.startswith('program:')])
    groups = {key: [] for key in GROUPS}
    for key in sorted(pins, key=lambda key: (pins[key]['pinned_at'], key)):
        pin = pins[key]
        if not key.startswith('program:'):
            continue
        core = core_of(key.split(':', 1)[1])
        card = cards.load(core)
        root = f'[ap:{core}]'
        live = True if root in active else False if status == 0 else None
        # The boom supplies no historical quiet-since evidence. Unknown is
        # deliberately None; a CLI invocation never invents a ten-minute death.
        # The lifecycle is Program Core's one reading: the seal's outcome and the card's typed seal request.
        life = rules.lifecycle(seals.get(core), request=(card or {}).get('seal_request'))
        sealed = life['sealed']
        mark = pin.get('mark')
        verdict, reason = group(card, live=live, quiet_since=None, sealed=life, mark=mark, pause=paused.get(core))
        row = {'core': core, 'root': root, 'title': (card or {}).get('title') or root,
               'kind': (card or {}).get('kind'), 'group': verdict, 'reason': reason,
               'live': live, 'sealed': sealed is not None, 'seal_outcome': sealed, 'mark': mark,
               **{part: (card or {}).get(part) for part in ('purpose', 'result', 'owed', 'card')},
               'from_workflowy_at': (card or {}).get('workflowy_modified')}
        groups[verdict].append(row)
    return {'schemaVersion': 1, 'as_of': time.time(),
            'groups': [{'key': key, 'programs': groups[key]} for key in GROUPS]}


async def inventory(pins):
    try:
        return await asyncio.to_thread(pane_cards)
    except Exception:
        return await fallback_cards(pins)


def parser():
    p = argparse.ArgumentParser(description='Favorite programs in the same five groups as 📇 Cards.')
    p.add_argument('--clear', nargs='*', metavar='CORE', help='no cores: clear only forgettable (never a paused '
                                                               'program); explicit cores: those stars')
    mark = p.add_mutually_exclusive_group()
    mark.add_argument('--keep', nargs='+', metavar='CORE', help='mark existing stars Keep')
    mark.add_argument('--unkeep', nargs='+', metavar='CORE', help='remove the Keep mark')
    p.add_argument('--sync', action='store_true', help='heal every favorite from Workflowy in one bounded throwaway process')
    p.add_argument('--json', action='store_true', help='emit the popup’s API envelope, with the full cleared entries when clearing')
    return p


# @beacon[
#   id=oc-starred@run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The agent twin of Cards: pane first or active local stars in timestamp/key order with cards/seals, boom liveness and Program Core's pause (program_cards.pauses) through the one group rule, so a paused program is in Paused and --clear (forgettable only) never clears its star; Keep/unkeep/Clear use SessionPins directly, whose program Clear retains exact metadata for restar. No confirmation; bounded throwaway sync heals active favorites without stale overwrite. --json Clear reports each removed star's whole entry (mark, notes and every other field), the exact Undo evidence, beside the unchanged view.,
# ]
async def run(args):
    pins = SessionPins()
    for cores, value in ((args.keep, 'keep'), (args.unkeep, None)):
        for core in cores or []:
            if not pins.mark('program:' + core_of(core), value):
                print(f'starred: {core} is not starred; mark unchanged.', file=sys.stderr)
    stars = pins.all()
    if args.sync:
        for note in await sync_bounded([key.split(':', 1)[1] for key in stars if key.startswith('program:')]):
            print(f'starred: {note}', file=sys.stderr)
    data = await inventory(stars)
    if args.clear is not None:
        cores = ([core_of(core) for core in args.clear] if args.clear else
                 [row['core'] for g in data['groups'] if g['key'] == 'forgettable' for row in g['programs']])
        removed = pins.remove_many(['program:' + core for core in cores])
        cleared = [{'core': key.split(':', 1)[1], **entry} for key, entry in removed.items()]
        # The returned view is the same snapshot less the actual cleared stars.
        gone = {row['core'] for row in cleared}
        for g in data['groups']:
            g['programs'] = [row for row in g['programs'] if row['core'] not in gone]
        data['cleared'] = cleared
        if not args.json:
            for row in cleared:
                print(f'Cleared {row["core"]} · pinned_at {row["pinned_at"]}')
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print('⭐ Favorites · ' + ' · '.join(f'{GROUP_TITLES[GROUPS.index(g["key"])]}: {len(g["programs"])}' for g in data['groups']))
        for g in data['groups']:
            if not g['programs']:
                continue
            print('\n' + GROUP_TITLES[GROUPS.index(g['key'])])
            for row in g['programs']:
                print(f'  {row["root"]} · {row["title"]} · {row["reason"]}')
                for item in (row.get('owed') or {}).get('items') or []:
                    print('    ' + item)
    return 0


def main(argv=None):
    try:
        return asyncio.run(run(parser().parse_args(argv)))
    except Exception as error:
        print(f'starred: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
