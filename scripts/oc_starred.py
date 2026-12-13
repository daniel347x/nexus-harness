#!/usr/bin/env python3
"""The agent's twin of the favorite-cards popup, using its API and shared owners."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from oc_common import WorkflowyHTTP, cap_list
from oc_pins import SessionPins
from program_cards import ProgramCards, GROUPS, GROUP_TITLES, core_of, group, owed_line, pauses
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
    """Active stars in original timestamp/key order, reading the structured running envelope; never infer death from age."""
    from oc_running import running_envelope
    from engine.meta import rules
    try:
        envelope = await running_envelope(no_workflowy=True, verify_programs=False)
    except Exception as error:
        envelope = {'status': 'error', 'sessions': []}
        print(f'starred: liveness unavailable: {error}', file=sys.stderr)
    complete = isinstance(envelope, dict) and envelope.get('status') == 'ok'
    active = {row['program'] for row in (envelope.get('sessions') or ())
              if isinstance(row, dict) and row.get('program')}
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
        live = True if root in active else False if complete else None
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
    p.add_argument('--all', action='store_true', help='include finished and forgettable programs (and their full card bodies in --json)')
    p.add_argument('--json', action='store_true', help='emit compact groups JSON (omits finished bodies unless --all), with cleared entries when clearing')
    return p


_FORGETTABLE_BODY_KEYS = ('purpose', 'progress', 'result', 'reports', 'owed')
_JSON_KEEP_KEYS = ('schemaVersion', 'as_of', 'groups', 'cleared')


def _compact_json(data, *, include_all=False):
    """CLI JSON envelope: keep groups (and cleared), drop App-internal polling extras and finished card bodies unless --all."""
    out = {k: data[k] for k in _JSON_KEEP_KEYS if k in data}
    groups = []
    for g in data.get('groups') or []:
        if g.get('key') == 'forgettable' and not include_all:
            programs = [{k: v for k, v in row.items() if k not in _FORGETTABLE_BODY_KEYS}
                        for row in g.get('programs') or []]
            groups.append({**g, 'programs': programs})
        else:
            groups.append(g)
    out['groups'] = groups
    return out


# @beacon[
#   id=oc-starred@run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The agent twin of Cards: pane first or active local stars in timestamp/key order with cards/seals, boom liveness and Program Core's pause through the one group rule; default text collapses Finished and forgettable to one cap_list line (--all expands); --json drops App-internal seals/reports/card_cores extras and finished card bodies unless --all, keeping full cleared Undo entries. Keep/unkeep/Clear use SessionPins directly.,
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
        print(json.dumps(_compact_json(data, include_all=args.all), ensure_ascii=False))
    else:
        print('⭐ Favorites · ' + ' · '.join(f'{GROUP_TITLES[GROUPS.index(g["key"])]}: {len(g["programs"])}' for g in data['groups']))
        for g in data['groups']:
            if not g['programs']:
                continue
            print('\n' + GROUP_TITLES[GROUPS.index(g['key'])])
            if g['key'] == 'forgettable':
                shown, more = cap_list(g['programs'], None if args.all else 0, noun='finished', flag='--all')
            else:
                shown, more = g['programs'], None
            for row in shown:
                print(f'  {row["root"]} · {row["title"]} · {row["reason"]}')
                for item in (row.get('owed') or {}).get('items') or []:
                    print('    ' + owed_line(item))
            if more:
                print('  ' + more)
    return 0


def main(argv=None):
    try:
        return asyncio.run(run(parser().parse_args(argv)))
    except Exception as error:
        print(f'starred: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
