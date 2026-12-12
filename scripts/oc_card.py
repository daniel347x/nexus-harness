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
import uuid

from oc_common import WorkflowyHTTP, prose_flag
from program_cards import ProgramCards, render_note, replace_parts
from workflowy_invocation import tool_error_code

# The structured fields one Owed record carries; ProgramCards.structured_owed validates their values.
_OWED_FIELDS = ('owed_id', 'action_kind', 'text', 'state', 'owners', 'urgency', 'source_ref', 'version')


def default_writer():
    # Reuse the launcher's nearest-runtime caller rule when both ids were inherited.
    from oc_launch import launched_by
    return os.environ.get('OC_CARD_BY') or launched_by() or 'oc.sh card'


# @beacon[
#   id=oc-card@owed_arguments,
#   slice_labels=opc-cards-reports,opc-basic,
#   kind=ast,
#   comment=Translate the typed Owed flags into the records ProgramCards.write takes: --owed-item text with --owed-owners/--owed-kind/--owed-urgency, --owed-json items preserving supplied ids states and versions, and --owed-close ids; the legacy --owed spelling survives only as an explicit none, and no Dan:/Manager: prefix is ever parsed. A new item's owed_id is generated once here so the same call passes a stable id to every writer.,
# ]
def owed_arguments(args):
    """The write's ``(owed, owed_close)``: None preserves, [] clears, or typed Owed records."""
    from actors_vocab import normalize_owed_owners
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_STATES, OWED_URGENCIES

    def owners_of(value):
        if isinstance(value, str):
            value = value.split(',')
        try:
            return list(normalize_owed_owners(value))
        except ValueError as error:
            raise ValueError(f'Owed owners: {error}') from None

    def choice(value, field, allowed):
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f'Owed {field} is one of {", ".join(allowed)}, not {value!r}')
        return value

    default_owners = owners_of(args.owed_owners)
    default_kind = choice(args.owed_kind, 'kind', OWED_ACTION_KINDS)
    default_urgency = choice(args.owed_urgency, 'urgency', OWED_URGENCIES)
    items, seen = [], set()

    def add(raw):
        if not isinstance(raw, dict):
            raise ValueError('--owed-json holds Owed item objects, not prose lines')
        unknown = sorted(set(raw) - set(_OWED_FIELDS))
        if unknown:
            raise ValueError(f'an Owed item has no {unknown[0]!r} field; it takes {", ".join(_OWED_FIELDS)}')
        body = raw.get('text')
        if not isinstance(body, str) or not body.strip():
            raise ValueError('an Owed item needs its text')
        ident = raw.get('owed_id')
        if ident is None:
            ident = uuid.uuid4().hex
        if not isinstance(ident, str) or not ident.strip():
            raise ValueError("an Owed item's owed_id is non-empty text")
        ident = ident.strip()
        if ident in seen:
            raise ValueError(f'duplicate Owed id in this call: {ident}')
        seen.add(ident)
        item = {'owed_id': ident,
                'action_kind': choice(raw.get('action_kind', default_kind), 'action_kind', OWED_ACTION_KINDS),
                'text': ' '.join(body.split()),
                'state': choice(raw.get('state', 'open'), 'state', OWED_STATES),
                'owners': owners_of(raw.get('owners', default_owners)),
                'urgency': choice(raw.get('urgency', default_urgency), 'urgency', OWED_URGENCIES)}
        if raw.get('source_ref') is not None:
            source = raw['source_ref']
            if not isinstance(source, str) or not source.strip():
                raise ValueError("an Owed item's source_ref is non-empty text or null")
            item['source_ref'] = source.strip()
        if raw.get('version') is not None:
            version = raw['version']
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise ValueError("an Owed item's version is a positive integer")
            item['version'] = version
        items.append(item)

    for text in args.owed_item or ():
        add({'text': text})
    if args.owed_json is not None:
        try:
            payload = json.loads(args.owed_json)
        except json.JSONDecodeError as error:
            raise ValueError(f'--owed-json is not JSON ({error})') from None
        if isinstance(payload, dict):
            payload = [payload]
        if not isinstance(payload, list):
            raise ValueError('--owed-json is a JSON array of Owed items, or one item object')
        for raw in payload:
            add(raw)

    cleared = args.owed is not None
    for value in args.owed or ():
        if str(value).strip().lower() != 'none':
            raise ValueError("--owed takes only 'none' to clear Owed; write an item with --owed-item TEXT "
                             '(owners from --owed-owners) or a structured --owed-json item')
    closes = [str(value).strip() for value in (args.owed_close or ())]
    if any(not ident for ident in closes):
        raise ValueError('--owed-close takes the Owed id to close')
    if len(set(closes)) != len(closes):
        raise ValueError('--owed-close names the same Owed id twice')
    if cleared and (items or closes):
        raise ValueError('--owed none clears Owed and cannot be combined with --owed-item, --owed-json '
                         'or --owed-close')
    if cleared:
        return [], None
    supplied = args.owed_item is not None or args.owed_json is not None
    return (items if supplied else None), (closes or None)


def validate_birth(purpose, owed=None, *, by='launcher'):
    """Use the grammar owner's checks before a launch's first side effect; ``owed`` is structured records."""
    if purpose is None:
        raise ValueError('--purpose is required at program birth')
    return replace_parts({}, by=by, at=time.time(), purpose=purpose, owed=owed)


async def write_birth(wf, root, *, purpose, owed=None, by='launcher', kind=None):
    """One best-effort birth write; an unknown write requires read-back, not a blind repair command.

    A failed birth's repair is typed: structured Owed goes back as ``--owed-json`` (its supplied ids kept),
    never as prose ``Dan:`` / ``Manager:`` lines, and an unacknowledged write is never repeated for the caller.
    """
    from engine.prog.cards import CardsNotMigrated
    try:
        return await ProgramCards().write(wf, root, by=by, purpose=purpose, owed=owed, kind=kind)
    except CardsNotMigrated:
        raise                      # the cutover gate is the caller's to see, never a repairable card failure
    except Exception as error:
        if tool_error_code(error) in ('upstream_outcome_unknown', 'invocation_key_conflict'):
            print(f'⚠️ program {root} card outcome: {error}\n   Read back the card before retrying its write.', flush=True)
            return None
        repair = ['oc.sh', 'card', root, '--purpose', purpose, '--by', by]
        if isinstance(owed, (list, tuple)) and owed:
            repair += ['--owed-json', json.dumps(list(owed), ensure_ascii=False)]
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
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_URGENCIES
    p = argparse.ArgumentParser(description='Write or open one program’s Purpose, Progress, Result, Seal request, '
                                            'Owed card and typed Owed items.',
                                epilog='Every prose flag also takes --X-file PATH, or - for stdin: give long text, '
                                       '$ signs, backticks and quotes from a file or a quoted heredoc.')
    p.add_argument('program', help='[ap:CORE] or program root UUID')
    part = p.add_mutually_exclusive_group()
    prose_flag(p, '--purpose', group=part, help='what the program is for and why Dan wants it')
    prose_flag(p, '--result', group=part, help='what came out and what it means for Dan')
    prose_flag(p, '--progress', help="how far along the program is, its Conductor's rough estimate: start with a "
               "percentage when one number fits (~40%%, ~40%% · Leg 3 of 5), else one short sentence")
    prose_flag(p, '--owed', action='append',
               help="only 'none' now (clears Owed); write items with --owed-item or --owed-json — "
                    "Dan:/Manager: prose is no longer parsed")
    prose_flag(p, '--seal-request', metavar='WHY',
               help="the program's typed request that the Manager seal it, why in a line (the card's Seal part; "
                    "never an Owed line), or none to withdraw it; a seal fulfils it, nothing more is written")
    prose_flag(p, '--owed-item', action='append', metavar='TEXT',
               help='repeatable typed Owed item text; owners, kind and urgency come from the flags below')
    prose_flag(p, '--owed-json', metavar='JSON',
               help='structured Owed input: a JSON array of item objects, or one object, with '
                    'owed_id, action_kind, text, state, owners, urgency, source_ref and version')
    p.add_argument('--owed-owners', metavar='dan,manager', default='dan',
                   help='comma-separated owners for --owed-item and any --owed-json item without owners '
                        '(default: dan)')
    p.add_argument('--owed-kind', choices=OWED_ACTION_KINDS, default='action',
                   help='action kind for new Owed items (default: action)')
    p.add_argument('--owed-urgency', choices=OWED_URGENCIES, default='batch',
                   help='urgency for new Owed items (default: batch)')
    p.add_argument('--owed-close', action='append', metavar='ID',
                   help='repeatable: close that Owed item as done through the card write')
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
#   comment=The one typed Card CLI delegates structured Owed items owners kinds urgency and closes to ProgramCards; preserves caller holds halt pins Progress passive Seal and done-report policies with file twins, renders typed truth only, propagates CardsNotMigrated as exit 75, and recovers only a tagged post-commit projection failure through read-only sync rather than acknowledging pre-commit I/O or repeating a write.,

# ]
async def run(args):
    """Write through the typed owner; only a witnessed post-commit projection error is recoverable."""
    cards = ProgramCards()
    owed, owed_close = owed_arguments(args)
    writing = any(value is not None for value in (args.purpose, args.progress, args.result, args.owed,
                                                  args.owed_item, args.owed_json,
                                                  args.seal_request)) or owed_close is not None
    if writing or args.pin:
        require_hold(args.program)   # before the card write and before any halt pin
    if args.state and args.result is None:
        raise ValueError('--done/--halted accompanies --result')
    if (args.report is not None or args.no_report is not None) and args.result is None:
        raise ValueError('--report and --no-report accompany --result')
    if args.pin and args.state != 'halted':
        raise ValueError('--pin accompanies --halted')
    pinned = None
    try:
        async with WorkflowyHTTP() as wf:
            if writing:
                started = time.time()
                try:
                    card = await cards.write(wf, args.program, by=args.by, purpose=args.purpose,
                                             progress=args.progress, result=args.result, owed=owed,
                                             owed_close=owed_close, state=args.state, why=args.why,
                                             report=args.report, no_report=args.no_report,
                                             seal_request=args.seal_request)
                except OSError as error:
                    if not getattr(error, 'card_committed', False):
                        raise
                    # Only the writer's post-commit projection witness permits
                    # recovery. Pre-commit I/O must not acknowledge the old card.
                    # Recover typed truth on its own; never repeat cards.write.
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
    except Exception as error:
        from engine.prog.cards import CardsNotMigrated
        if isinstance(error, CardsNotMigrated):
            raise                  # the cutover gate reaches main as exit 75, never a local fallback
        if writing:
            raise
        try:
            card = cards.load(args.program)
        except CardsNotMigrated:
            raise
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
        label = card.get('title') or card.get('core') or args.program
        print(f'📇 Card · {label} · {card["root"]}\n\n{render_note(card)}')
    else:
        unchanged = (args.progress is not None and args.purpose is None and args.result is None and args.owed is None
                     and args.owed_item is None and args.owed_json is None and owed_close is None
                     and args.seal_request is None and (card.get('progress') or {}).get('at', started) < started)
        label = 'Progress unchanged' if unchanged else 'Card updated'
        print(f'📇 {label} · {card["root"]} · {card.get("title") or card.get("core") or args.program}')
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
        from engine.prog.cards import CardsNotMigrated
        print(f'card: {error}', file=sys.stderr)
        return 75 if isinstance(error, CardsNotMigrated) else 1


if __name__ == '__main__':
    raise SystemExit(main())
