"""Shared program-card writers and display projections over the one typed engine.

CardsStore owns Card and Owed facts. Room supplies every read; Workflowy notes
and compatibility JSON are one-way mirrors, never recovery authorities.
ProgRecords retains sole ownership of resume, Stop, waits and milestones.
The pure historical note parser remains available to the one-time importer.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import html
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import textwrap
import time
from zoneinfo import ZoneInfo

import oc_history_settings
import mark_files
from actors_vocab import format_owed_prefix, normalize_owed_owners

_UNSET = object()
_ALL_ROWS = 2**63 - 1


SCHEMA_VERSION = 1
CARD_TAG = 'prog-card'
FOOTER = 'Kept by oc.sh card · a hand edit shows the next time the card is opened.'
GROUPS = ('needs_you', 'running', 'paused', 'forgettable', 'unjudged')
GROUP_TITLES = ('Needs you', 'Running', 'Paused', 'Finished and forgettable', 'Not yet judged')
PARTS = ('purpose', 'progress', 'result', 'seal_request', 'reports', 'owed')
# Each part's heading in the note; the Seal part is the program's typed request that the Manager seal it (R8 of
# [ap:R8L9XH]), never an Owed line. It sits after Result so a reader older than it reads it as the Result's last lines.
TITLES = {'purpose': 'Purpose', 'progress': 'Progress', 'result': 'Result', 'seal_request': 'Seal',
          'reports': 'Reports', 'owed': 'Owed'}
_KEYS = {title: key for key, title in TITLES.items()}
SEAL_REQUESTED = 'requested'    # the Seal part's stamp word: the request is written once; a seal fulfils it, by derivation
WARN_CHARS, MAX_CHARS = 700, 1400
DONE_SUMMARY_CHARS = 240
REPORT_LINES = 10               # HTML report lines on a card, newest creation first; the ones that leave are counted
NO_REPORT_CHARS = 200           # --no-report: why a done stop has no report, in a line
DONE_NEEDS_REPORT = True        # the done rule (a done Result names its report or says why none); on since the release
QUIET_GRACE = 600
EASTERN = ZoneInfo('America/New_York')
_CORE = re.compile(r'(?:\[ap:([A-Z0-9]{6})\]|([A-Z0-9]{6}))\Z')
_AP = re.compile(r'\[ap:([A-Z0-9]{6})\]')
_TAGS = re.compile(r'(?:\s+#[\w-]+)+\s*\Z')
_HEADER = re.compile(r'^\*\*(Purpose|Progress|Result|Seal|Reports|Owed)\*\* · (\d{4}-\d\d-\d\d \d\d:\d\d) · (.+)$',
                     re.M)
_SECTION = re.compile(r'^\*\*(Purpose|Progress|Result|Seal|Reports|Owed)\*\*(?:[ \t]*·[^\n]*)?$', re.M)
_REPORT = re.compile(r'(?P<name>.+) · \[ap:(?P<id>[A-Z0-9]{6})\] · '
                     r'(?:being written since (?P<since>\d\d:\d\d)|(?P<address>\S+))')
_EARLIER = re.compile(r'\+(\d+) earlier, tagged #prog-html under this program')


def core_of(handle: str) -> str:
    """Local-file key; write/sync also accept UUIDs, resolving through their read."""
    match = _CORE.fullmatch(handle) if isinstance(handle, str) else None
    if not match:
        raise ValueError('a program CORE or [ap:CORE] is required')
    return match.group(1) or match.group(2)


def program_title(name: str) -> str:
    """The whole root title, minus AP-ID, tags and the decorated program prefix."""
    name = re.sub(r'^\[ap:[A-Z0-9]{6}\]\s*', '', name.strip())
    name = _TAGS.sub('', name).strip()
    return re.sub(r'^[^\w]*(?:QUICK\s+)?PROGRAM\s*(?:·|:)\s*', '', name).strip()


def _stamp(at):
    return datetime.fromtimestamp(at, EASTERN).strftime('%Y-%m-%d %H:%M')


def _at(stamp):
    value = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    return (value if value.tzinfo else value.replace(tzinfo=EASTERN)).timestamp()


def _text(value, part, warn):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{part} needs non-empty text')
    value = value.strip()
    if len(value) > MAX_CHARS:
        raise ValueError(f'{part} is {len(value)} characters; maximum {MAX_CHARS}')
    if len(value) > WARN_CHARS:
        warn(f'{part} is {len(value)} characters (aim for {WARN_CHARS} or fewer)')
    return value


def _warn(message):
    print(f'⚠️ {message}', file=sys.stderr)


def _progress_text(value, warn):
    """Keep Progress to one line under the shared part limits."""
    if not isinstance(value, str):
        raise ValueError('Progress needs non-empty text')
    return _text(' '.join(value.split()), 'Progress', warn)


def _clears(value):
    """--seal-request none: withdraw the request (the Seal part leaves the card)."""
    return isinstance(value, str) and value.strip().lower() == 'none'


def _seal_why(value, warn):
    """The Seal part's why: one line under the shared part limits; 'none' is the withdrawal, never a why."""
    if not isinstance(value, str):
        raise ValueError('--seal-request needs its reason, in a line (or none)')
    return _text(' '.join(value.split()), 'Seal request', warn)


def _done_progress(text):
    """Excerpt the agent's opening sentence; never invent or classify an outcome."""
    text = ' '.join((text or '').split())
    end = re.search(r'[.!?]["\'’”)\]]*(?=\s|$)', text)
    if end:
        text = text[:end.end()]
    summary = textwrap.shorten(text, width=DONE_SUMMARY_CHARS, placeholder='…',
                               break_long_words=False, break_on_hyphens=False)
    return '100% · done' + (f' — {summary}' if summary and summary != '…' else '')


def structured_owed(value, *, warn=_warn):
    """Validate explicit Owed records without deriving actors or actions from prose."""
    from engine.prog.cards import OWED_ACTION_KINDS, OWED_STATES, OWED_URGENCIES
    if _clears(value):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError('Owed needs structured records, or none to clear it')
    items, seen = [], set()
    for raw in value:
        if not isinstance(raw, dict):
            raise ValueError('Owed needs structured records, not Dan: or Manager: strings')
        item = deepcopy(raw)
        for field in ('owed_id', 'text'):
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError(f'Owed {field} needs non-empty text')
            item[field] = item[field].strip()
        if item['owed_id'] in seen:
            raise ValueError(f'duplicate Owed id: {item["owed_id"]}')
        seen.add(item['owed_id'])
        item['owners'] = list(normalize_owed_owners(item.get('owners')))
        for field, allowed, default in (('action_kind', OWED_ACTION_KINDS, 'action'),
                                        ('state', OWED_STATES, 'open'),
                                        ('urgency', OWED_URGENCIES, 'batch')):
            item.setdefault(field, default)
            if item[field] not in allowed:
                raise ValueError(f'Owed {field} must be one of {", ".join(allowed)}')
        if item.get('source_ref') is not None and (
                not isinstance(item['source_ref'], str) or not item['source_ref'].strip()):
            raise ValueError('Owed source_ref needs non-empty text or null')
        if 'version' in item and (type(item['version']) is not int or item['version'] < 1):
            raise ValueError('Owed version must be a positive integer')
        items.append(item)
    _text('\n'.join(owed_line(i) for i in items) or 'none', 'Owed', warn)
    return items


def owed_line(item):
    """One-way owner labels; historical parser output is rendered, never interpreted."""
    if isinstance(item, dict):
        return f'{format_owed_prefix(item["owners"])}: {item["text"]}'
    return str(item)


def dan_owed(owed):
    """Open typed items containing Dan, including joint ownership."""
    items = owed.get('items') if isinstance(owed, dict) else owed
    return [i for i in items or () if isinstance(i, dict)
            and i.get('state') == 'open' and 'dan' in (i.get('owners') or ())]


def room_data(answer, *, missing=False):
    """Unwrap Room without turning migration or read failure into an empty answer."""
    from engine.prog.cards import CardsNotMigrated
    from engine.store import ProgNotMigrated
    error = (answer or {}).get('error') or {}
    code = error.get('code')
    message = error.get('message') or 'Room card read failed'
    if code == 'cards_migration_pending':
        raise CardsNotMigrated(message)
    if code == 'prog_migration_pending':
        raise ProgNotMigrated(message)
    if code == 'not_found' and missing:
        return None
    if code or not isinstance(answer, dict) or not answer.get('ok'):
        raise RuntimeError(message)
    return answer.get('data') or {}


def room_items(answer):
    data = room_data(answer)
    return answer.get('items') if answer.get('items') is not None else data.get('items', [])


def index_reports(items):
    """Index one report batch by home and also_program links, once per program and report AP."""
    indexed, seen = {}, set()
    for item in items:
        programs = {item['home_program']} if item.get('home_program') is not None else set()
        programs.update(link['target_ap'] for link in item.get('links') or ()
                        if link.get('link_kind') == 'also_program')
        for program in programs:
            key = (program, item['report_ap'])
            if key not in seen:
                indexed.setdefault(program, []).append(item)
                seen.add(key)
    return indexed


# @beacon[
#   id=program-cards@typed_card,
#   slice_labels=opc-cards-reports,opc-basic,opc-pane,
#   kind=ast,
#   comment=Project flat Room Cards and typed Owed and reports without hydration; preserve IDs versions provenance and creation order while a reused writing report displays its latest typed brief opening clock.,
# ]
def typed_card(row, *, owed=None, reports=None):
    """Preserve flat facts and ten report lines, keeping creation and latest opening clocks distinct."""
    if row is None:
        return None
    card = deepcopy(row)
    core = core_of(card['program'])
    card.update(schemaVersion=SCHEMA_VERSION, core=core, root=card['program'],
                card=card.get('card_ap'), title=card.get('title'),
                written_at=card.get('updated_at'), source='room',
                state_seen=None, workflowy_modified=None)
    for key in ('purpose', 'progress', 'result'):
        card[key] = None
        if row.get(f'{key}_text') is not None:
            card[key] = {field: row.get(f'{key}_{field}') for field in ('text', 'at', 'by')}
    if card['purpose'] is not None:
        card['purpose'].update(rev=row.get('purpose_rev') or 1, why=row.get('purpose_why'))
    if card['result'] is not None:
        card['result'].update(state=row.get('result_state'), report_ap=row.get('result_report_ap'),
                              no_report_reason=row.get('result_no_report_reason'))
    if 'seal_request' not in card:
        card['seal_request'] = ({'why': row['seal_request_why'], 'at': row.get('seal_request_at'),
                                 'by': row.get('seal_request_by')} if row.get('seal_request_why') else None)
    owed = (row.get('owed') or {}).get('items', []) if owed is None else owed
    card['owed'] = {'items': deepcopy(owed), 'at': max(
        (i.get('updated_at') or 0 for i in owed), default=row.get('updated_at')), 'by': None}
    reports = (row.get('reports') or []) if reports is None else reports
    report_items = []
    for report in reports:
        if 'report_ap' not in report:
            raise ValueError('reports must come from typed Room report rows')
        ident = core_of(report['report_ap'])
        item = {**deepcopy(report), 'id': ident, 'name': report['title']}
        if report.get('state') == 'landed':
            import phone_links_server
            item['address'] = phone_links_server.address(ident)
        else:
            latest = max(report.get('briefs') or (), key=lambda b: b['seq'], default={})
            opened_at = latest.get('opened_at') or report['created_at']
            item['since'] = datetime.fromtimestamp(opened_at, EASTERN).strftime('%H:%M')
        report_items.append(item)
    report_items.sort(key=lambda i: (i['created_at'], i['id']), reverse=True)
    visible = report_items[:REPORT_LINES]
    if len(report_items) > REPORT_LINES:
        visible.append({'earlier': len(report_items) - REPORT_LINES})
    card['reports'] = ({'items': visible, 'at': max(
        max(i.get('updated_at') or i.get('landed_at') or i['created_at'],
            max((b['opened_at'] for b in i.get('briefs') or ()), default=i['created_at']))
        for i in report_items),
                        'by': 'oc.sh html'} if report_items else None)
    if card['result'] is not None:
        reference = row.get('result_report_ap')
        if reference:
            item = next((i for i in report_items if i['report_ap'] == reference), None)
            if item is not None:
                card['result']['text'] += '\n\n' + _report_result_line({'items': [item]}, reference)
        elif row.get('result_no_report_reason'):
            card['result']['text'] += '\n\nHTML report: none — ' + row['result_no_report_reason']
    return card


def report_line(item: dict) -> str:
    """One Reports item as its card line (no leading '- '); the one place the line grammar is written."""
    if 'earlier' in item:
        return f"+{item['earlier']} earlier, tagged #prog-html under this program"
    if 'id' not in item:
        return item.get('text') or ''
    return f"{item['name']} · [ap:{item['id']}] · {item.get('address') or 'being written since ' + item['since']}"


def _report_item(line):
    """A Reports line as data: {id, name, address} | {id, name, since} | {earlier: N} | {text} (anything else)."""
    if match := _REPORT.fullmatch(line):
        return {'id': match['id'], 'name': match['name'],
                **({'since': match['since']} if match['since'] else {'address': match['address']})}
    if match := _EARLIER.fullmatch(line):
        return {'earlier': int(match[1])}
    return {'text': line}


def _report_add(value):
    """The door's report as one card item: {id, name, address} once landed, else {id, name, since} (Eastern HH:MM;
    epoch seconds are formatted so), with optional actual created_at epoch seconds."""
    if not isinstance(value, dict) or not isinstance(value.get('id'), str) or not _CORE.fullmatch(value['id']):
        raise ValueError("report_add needs the report's id, its CORE or [ap:CORE]")
    name = ' '.join(str(value.get('name') or '').split())
    address, since = value.get('address'), value.get('since')
    if not name:
        raise ValueError('report_add needs the report\'s name')
    if (address is None) == (since is None):
        raise ValueError('report_add takes address (landed) or since (being written), one of the two')
    created = value.get('created_at')
    if created is not None:
        if not isinstance(created, (int, float)) or isinstance(created, bool):
            raise ValueError('created_at is the report creation time in epoch seconds')
        try:
            datetime.fromtimestamp(created, timezone.utc)
        except (ValueError, OverflowError, OSError) as exc:
            raise ValueError('created_at is the report creation time in epoch seconds') from exc
    extra = {'created_at': created} if created is not None else {}
    if address is not None:
        if not isinstance(address, str) or len(address.split()) != 1:
            raise ValueError('a report\'s address is one URL')
        return {'id': core_of(value['id']), 'name': name, 'address': address.strip(), **extra}
    if isinstance(since, (int, float)) and not isinstance(since, bool):
        since = datetime.fromtimestamp(since, EASTERN).strftime('%H:%M')
    if not isinstance(since, str) or not re.fullmatch(r'\d\d:\d\d', since):
        raise ValueError('since is the Eastern HH:MM the report was opened')
    return {'id': core_of(value['id']), 'name': name, 'since': since, **extra}


def _with_report(prior, item, *, at, by):
    """Retain REPORT_LINES newest creations, replacing an ID without losing known creation metadata.

    Undated legacy reports keep their relative order after dated reports. Dropped
    lines join the existing earlier count; hand-edited text stays verbatim.
    """
    items = (prior or {}).get('items') or []
    old = next((i for i in items if i.get('id') == item['id']), None)
    if item.get('created_at') is None and old and old.get('created_at') is not None:
        item = {**item, 'created_at': old['created_at']}
    reports = [item] + [i for i in items if i.get('id') and i['id'] != item['id']]
    reports.sort(key=lambda i: (i.get('created_at') is not None, i.get('created_at') or 0), reverse=True)
    earlier = sum(i['earlier'] for i in items if 'earlier' in i) + max(0, len(reports) - REPORT_LINES)
    kept = reports[:REPORT_LINES] + [i for i in items if 'text' in i]
    return {'items': kept + ([{'earlier': earlier}] if earlier else []), 'at': at, 'by': by}


def _landed(result, item):
    """A landing takes ' (being written)' off the Result's last line for that report; the Result's stamp stays."""
    if 'address' not in item:
        return result
    lines = (result.get('text') or '').split('\n')
    if re.fullmatch(rf'HTML report → .+ · \[ap:{item["id"]}\] · \S+ \(being written\)', lines[-1]):
        lines[-1] = lines[-1][:-len(' (being written)')]
        return {**result, 'text': '\n'.join(lines)}
    return result


def _newest(reports):
    item = next((i for i in (reports or {}).get('items') or [] if i.get('id')), None)
    return f"{item['name']} [ap:{item['id']}]" if item else 'none yet'


def _report_flags(result, report, no_report):
    """--report/--no-report: each only with a Result, never both; checked before anything is read or written."""
    if (report is not None or no_report is not None) and result is None:
        raise ValueError('--report and --no-report accompany --result')
    if report is not None and no_report is not None:
        raise ValueError('--report or --no-report, not both')
    if report is not None and (not isinstance(report, str) or not _CORE.fullmatch(report)):
        raise ValueError('--report takes the report\'s [ap:CORE]')
    if no_report is not None:
        why = ' '.join(no_report.split()) if isinstance(no_report, str) else ''
        if not why:
            raise ValueError('--no-report needs its reason, in a line')
        if len(why) > NO_REPORT_CHARS:
            raise ValueError(f'--no-report is {len(why)} characters; maximum {NO_REPORT_CHARS}')
        return f'HTML report: none — {why}'
    return None


def _report_result_line(reports, report):
    """--report's line for the Result: the report must be on this card, landed or still being written."""
    ident = core_of(report)
    item = next((i for i in (reports or {}).get('items') or [] if i.get('id') == ident), None)
    if item is None:
        raise ValueError(f'HTML report [ap:{ident}] is not on this card (newest: {_newest(reports)}); '
                         'oc.sh html open puts a report on its card')
    if item.get('address'):
        return f"HTML report → {item['name']} · [ap:{ident}] · {item['address']}"
    import phone_links_server  # the one composer of a report's address (B §4)
    return f"HTML report → {item['name']} · [ap:{ident}] · {phone_links_server.address(ident)} (being written)"


def _report_refusal(reports):
    """The done rule's teaching refusal (page B §2); ProgramCards.write puts the program's root in for ‹ROOT›."""
    return ('❌ A done Result names its HTML report, or says why there is none. Nothing was written.\n'
            '   · it has landed, or is being written:   add  --report "[ap:‹ID›]"     '
            f'(newest on this card: {_newest(reports)})\n'
            '   · none yet: start one, then run this again (about half an hour; 🎼 HTML REPORT · taking a request '
            '[ap:GHP6FU] §0):\n'
            '       oc.sh html open --about "[ap:‹ROOT›]" --name "‹what the page is›" --trigger stop'
            '     (then the two commands it prints)\n'
            '   · this stop has none:   add  --no-report "‹why, in a line›"     (it is shown on the card)')


# @beacon[
#   id=program-cards@parse_note,
#   slice_labels=opc-basic,opc-pane,opc-cards-reports,
#   kind=ast,
#   comment=Parse stamped Purpose/Progress/Result/Seal/Reports/Owed without hand-edit length gates; exclude the footer wherever it occurs, accept Done/Halted/Running case variants, retain revision reasons and allow the door to repair a supplied part with damaged stamp syntax. The Seal part (stamped · requested) is the typed seal request, {why, at, by} under seal_request (R8). Reports lines become items: {id, name, address} or {id, name, since} for the door's lines, {earlier: N} for the counting line, {text} for any other (a hand edit, kept as written).,
# ]
def parse_note(note: str, *, replacing=()) -> dict:
    """Return purpose/progress/result/seal_request/reports/owed (None when absent), including purpose.why.

    Empty notes are useful before birth. Read-side parsing does not enforce the
    writer's length advice/refusal: a long hand edit is still Dan's readable text.
    The door can skip parts it is explicitly replacing, so a damaged stamp in
    that part never prevents its repair; other parts remain read verbatim.
    Reports items are data, so no reader parses card text again. The Seal part
    reads as seal_request {why, at, by}: the program's typed request that the
    Manager seal it, never an Owed line, and never inferred from any prose.
    """
    parts = dict.fromkeys(PARTS)
    body = '\n'.join(line for line in note.strip().splitlines() if line.strip() != FOOTER)
    matches = list(_SECTION.finditer(body))
    for index, match in enumerate(matches):
        key = _KEYS[match.group(1)]
        if key in replacing:
            continue
        header = _HEADER.fullmatch(match.group())
        if not header:
            raise ValueError(f'{TITLES[key]} stamp is not recognized; ' + (
                'the next oc.sh html land rewrites the part' if key == 'reports' else
                f'replace it with oc.sh card --{key.replace("_", "-")}'))
        text = body[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(body)].strip()
        by, extra = header.group(3), {}
        if key == 'purpose':
            rev = re.fullmatch(r'(.+?) · rev (\d+) · (.+)', by)
            by, extra = (rev.group(1), {'rev': int(rev.group(2)), 'why': rev.group(3)}) if rev else (by, {'rev': 1})
        elif key == 'result':
            by, sep, state = by.rpartition(' · ')
            if not sep or state.lower() not in ('done', 'halted', 'running'):
                raise ValueError('Result stamp needs done, halted or running; replace it with oc.sh card --result')
            extra = {'state': state.lower()}
        elif key == 'seal_request':
            by, sep, word = by.rpartition(' · ')
            if not sep or word.lower() != SEAL_REQUESTED:
                raise ValueError('Seal stamp needs requested; replace it with oc.sh card --seal-request')
        part = {'at': _at(header.group(2)), 'by': by, **extra}
        if key in ('owed', 'reports'):
            # Keep informal hand-edited items visible, rather than rejecting a card.
            lines = [re.sub(r'^\s*-\s*', '', line).strip() for line in text.splitlines() if line.strip()]
            if key == 'owed':
                part['items'] = lines[1:] if lines and lines[0].lower() == 'none' else lines
            else:
                part['items'] = [_report_item(line) for line in lines]
        elif key == 'seal_request':
            part['why'] = text
        else:
            part['text'] = text
        parts[key] = part
    return parts


# @beacon[
#   id=program-cards@render_note,
#   slice_labels=opc-basic,opc-pane,opc-cards-reports,
#   kind=ast,
#   comment=Render the one-way short Card mirror with Eastern stamps and the passive Seal part; typed Owed owners become display labels only and report facts render through report_line.,
# ]
def render_note(parts: dict) -> str:
    """Render display parts only; typed owner labels are never read back as authority."""
    blocks = []
    for key in PARTS:
        part = parts.get(key)
        if part is None:
            continue
        heading = f'**{TITLES[key]}** · {_stamp(part["at"] or parts.get("updated_at") or 0)} · {part["by"] or "oc.sh card"}'
        if key == 'purpose' and part.get('rev', 1) > 1:
            heading += f' · rev {part["rev"]} · {part.get("why") or "revised"}'
        elif key == 'result':
            heading += f' · {part["state"]}'
        elif key == 'seal_request':
            heading += f' · {SEAL_REQUESTED}'
        if key == 'reports':
            lines = '\n'.join(f'- {report_line(item)}' for item in part['items'])
            blocks.append(f'{heading}\n\n{lines}' if lines else heading)
            continue
        text = (('\n'.join(f'- {owed_line(item)}' for item in part['items']
                          if not isinstance(item, dict) or item.get('state') == 'open') or 'none') if key == 'owed' else
                part['why'] if key == 'seal_request' else part['text'])
        blocks.append(f'{heading}\n\n{text}')
    return '\n\n'.join([*blocks, FOOTER])


# @beacon[
#   id=program-cards@replace_parts,
#   slice_labels=opc-basic,opc-pane,opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=Replace supplied typed display parts with existing length and done-report policies; a bare Result infers done or halted from state_seen (supplied by _state's root-note quick_state YAML read); structured Owed preserves owner IDs and versions, omission preserves obligations, explicit none clears, and a passive Seal request remains separate from the operational Seal Queue.,
# ]
def replace_parts(parts: dict, *, by: str, at: float, purpose=None, progress=None, result=None,
                  owed=None, state=None, state_seen=None, why='revised', warn=_warn,
                  report_add=None, report=None, no_report=None, seal_request=None) -> dict:
    """Pure typed edit. None or _UNSET means omitted; owed='none' or [] explicitly clears Owed.
    seal_request='‹why›' writes the Seal part {why, at, by}, the program's typed
    request that the Manager seal it (R8: never an Owed line; a seal fulfils it by
    derivation, so nothing is written at or after the seal); 'none' withdraws it.

    Ownership/high-confidence judgement belongs to the calling role, not a gate
    here. Full-program Result writes supply state (done, halted, or running).
    A bare Result infers quick_state, which must already be done or halted;
    an explicit running Result is not a stop and does not prefill a halt question.
    Progress collapses whitespace to one line under the same part limits.
    A done Result stamps omitted Progress as 100% · done with a short excerpt
    of its opening sentence. Explicit Progress wins, including an authored summary.
    Halted and running Results leave an omitted Progress untouched.
    report_add={id, name, address | since, created_at?} retains the ten newest
    report creations (only oc.sh html calls it). report="[ap:CORE]" (on this card) or
    no_report="why", each only with result, ends the Result's text with its
    report's line; the length limits count the caller's own text. While
    DONE_NEEDS_REPORT, a done Result with neither is refused.
    """
    owed = None if owed is _UNSET else owed
    updated = deepcopy(parts)
    if not isinstance(by, str) or not by.strip() or '\n' in by:
        raise ValueError('writer must be one non-empty line')
    none_line = _report_flags(result, report, no_report)
    if report_add is not None:
        item = _report_add(report_add)
        updated['reports'] = _with_report(updated.get('reports'), item, at=at, by=by)
        if updated.get('result'):
            updated['result'] = _landed(updated['result'], item)
    if purpose is not None:
        prior = parts.get('purpose')
        rev = prior.get('rev', 1) + 1 if prior else 1
        updated['purpose'] = {'text': _text(purpose, 'Purpose', warn), 'at': at, 'by': by, 'rev': rev}
        if rev > 1:
            updated['purpose']['why'] = ' '.join((why or 'revised').splitlines()).strip() or 'revised'
    if progress is not None:
        updated['progress'] = {'text': _progress_text(progress, warn), 'at': at, 'by': by}
    if result is not None:
        inferred = (state_seen or {}).get('value')
        if state is None:
            state = inferred
            if state not in ('done', 'halted'):
                raise ValueError('Result needs quick_state done/halted, or explicit done/halted for a full program')
        elif state not in ('done', 'halted', 'running'):
            raise ValueError('Result needs quick_state done/halted, or explicit done/halted for a full program')
        if state == 'done' and report is None and no_report is None and DONE_NEEDS_REPORT:
            raise ValueError(_report_refusal(updated.get('reports')))
        text = _text(result, 'Result', warn)
        line = none_line or (_report_result_line(updated.get('reports'), report) if report is not None else None)
        updated['result'] = {'text': f'{text}\n\n{line}' if line else text, 'at': at, 'by': by, 'state': state}
        if state == 'done' and progress is None:
            updated['progress'] = {'text': _done_progress(text), 'at': at, 'by': by}
        if owed is None:
            question = (state_seen or {}).get('question')
            if state == 'halted' and question:
                owed = [{'owed_id': 'halt-question', 'action_kind': 'decision',
                         'text': f'answer — {question}', 'state': 'open', 'owners': ['dan'], 'urgency': 'batch'}]
            elif updated.get('owed') is None:
                owed = []
    if owed is not None:
        items = structured_owed(owed, warn=warn)
        updated['owed'] = {'items': items, 'at': at, 'by': by}
    if seal_request is not None:
        updated['seal_request'] = None if _clears(seal_request) else {
            'why': _seal_why(seal_request, warn), 'at': at, 'by': by}
    if not updated.get('purpose'):
        raise ValueError('a new card needs Purpose')
    return updated


def _current(card):
    """The card's current Result state (done · halted · running, or None), decided by Program Core's one rule
    (engine.meta.rules.result_now: a resume after the Result supersedes it), never a copy of it here."""
    from engine.meta import rules
    return rules.result_now(rules.card_records(card))


def _current_done(result, resumed_at):
    """The done-transition rule: a current done Result (_current)."""
    return _current({'result': result, 'resumed_at': resumed_at}) == 'done'


# @beacon[
#   id=program-cards@display_card,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=The shared reader projection: copy a current done card and show 100% · done with the Result's opening-sentence excerpt when Progress is older, absent or the bare automatic done line. Older/absent Progress takes the Result's stamp; a bare line keeps its own. Reuse the writer's resume rule, preserve equal/newer authored words, and never change stored text or clocks.,
# ]
def display_card(card):
    """Project old finished cards for every reader without rewriting their record.

    Equal/newer authored words win; a bare automatic done line has no summary.
    Strict store reads bypass this view so sync, resume and unrelated writes
    preserve the raw parts.
    """
    if card is None:
        return None
    shown = deepcopy(card)
    result, progress = shown.get('result'), shown.get('progress')
    if _current_done(result, shown.get('resumed_at')):
        if ((progress or {}).get('at') or 0) < (result.get('at') or 0):
            shown['progress'] = {'text': _done_progress(result.get('text')), 'at': result['at'], 'by': result.get('by')}
        elif (progress or {}).get('text') == '100% · done':
            shown['progress']['text'] = _done_progress(result.get('text'))
    return shown


# @beacon[
#   id=program-cards@find_card,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Find the first exact trailing prog-card tag among direct children in document order; report duplicates but never create a second card or match a note mention/postfix tag.,
# ]
def find_card(children: list[dict], *, warn=_warn) -> dict | None:
    """The first wins, as the design specifies; completed children also count."""
    cards = []
    for child in children:
        tags = _TAGS.search(child.get('name') or '')
        if tags and f'#{CARD_TAG}' in tags.group().split():
            cards.append(child)
    if len(cards) > 1:
        warn(f'{len(cards)} prog-card children; using the first ({cards[0]["id"]})')
    return cards[0] if cards else None


def since_day(at) -> str:
    """'Dec 5' (Eastern), with the year when it is not this year's: the day a pause began, in the words of [ap:2UPBBM]
    §5.5 (*paused · since Dec 5*); '?' for a time Program Core does not give."""
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return '?'
    day = datetime.fromtimestamp(at, EASTERN)
    return f'{day:%b} {day.day}' + ('' if day.year == datetime.now(EASTERN).year else f', {day.year}')


def _paused_reason(card, pause) -> str:
    """The Paused group's reason: 'paused since Dec 5', and while the card's current Result is a halt, its question
    too (' · halted · ‹question›'): it waits on its card, parked, never answered by the pause."""
    reason = 'paused since ' + since_day(pause.get('since'))
    if card and card.get('purpose') and _current(card) == 'halted':
        seen = card.get('state_seen') or {}
        question = seen.get('question') if seen.get('value') == 'halted' else None
        reason += ' · halted' + (f' · {question}' if question else '')
    return reason


# @beacon[
#   id=program-cards@pauses,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Program Core's pause for each of these programs it reads paused (U03 2UPBBM §5.4, the card rule's one source of pause=): the App passes the App Room Hub's published snapshot and the pauses come from its RAM pauses_by_program projection (the builder's published pauses map is read the same way) with zero oc_meta.open_meta() or engine reader opens; without a snapshot one read of Program Core's index (overview(): every program's status), then program(p).pause for the paused ones only, never a fresh read, never the root note. → {core: pause} (since, by, via, why, ref, underlying; epoch seconds); Program Core unreadable → {} (no pause shown, never a guess; a pause written since the keeper's last pass shows at its next).,
# ]
def pauses(cores=None, *, meta=None, snapshot=None, now=None) -> dict:
    """{core: Program Core's pause} for each of ``cores`` whose pause is in force, never one guessed.

    ``snapshot`` is the App Room Hub's published snapshot (or the cards builder's publication): the App reads its
    frozen RAM ``pauses_by_program`` projection — the same canonical Room pause, built once per Hub lap — and never
    opens ``oc_meta.open_meta()`` or a store reader. A CLI call without a snapshot reads Program Core's index through
    ``meta`` (default: ``oc_meta.open_meta()``, the live store read-only) as before; none asked, none read. Many
    programs at once, as [ap:2UPBBM] §5.4 says: ``overview()`` for their statuses, then ``program(p)`` for the
    paused. ``cores=None`` reads every program; ``now`` preserves the caller's snapshot clock.
    Program Core unreadable → {}."""
    def core(handle):
        try:
            return core_of(handle)
        except ValueError:
            return None
    wanted = None if cores is None else {c for c in map(core, cores or ()) if c}
    if cores is not None and not wanted:
        return {}
    if snapshot is not None:
        source = getattr(snapshot, 'pauses_by_program', None)
        if not hasattr(source, 'items'):
            source = getattr(snapshot, 'pauses', None)
        if not hasattr(source, 'items'):
            return {}
        found = {}
        for handle, pause in source.items():
            identity = core(handle)
            if (wanted is None or identity in wanted) and hasattr(pause, 'items') and pause.get('in_force'):
                found[identity] = {key: value for key, value in pause.items()}
        return found
    try:
        if meta is None:
            import oc_meta
            meta = oc_meta.open_meta()
        paused = [c.handle for c in meta.overview().programs
                  if c.status == 'paused' and (wanted is None or core(c.handle) in wanted)]
    except Exception:  # noqa: BLE001 — Program Core unreadable: no pause is shown, never one guessed
        return {}
    found = {}
    for handle in paused:
        try:
            view = meta.program(handle)
        except Exception:  # noqa: BLE001 — that program unread now: shown as its card says
            continue
        if view.status == 'paused' and (view.pause or {}).get('in_force'):
            found[core(handle)] = view.pause
    return found


# @beacon[
#   id=program-cards@surface_group,
#   slice_labels=opc-basic,opc-pane,opc-programs,opc-cards-reports,
#   kind=ast,
#   comment=One string action-group projection for Room status and typed Dan-owned open Owed obligations: idle unfulfilled seal requests need attention while scheduled and bare waiting remain running; Manager-only or closed Owed rows do not trigger attention, and paused and unjudged stay distinct from forgettable.,
# ]
def surface_group(status, *, card=None, owed=None, unjudged=False, lifecycle=None, scheduled_wait=None) -> str:
    """Project canonical status with Dan-owned open obligations and unknown judgment."""
    if isinstance(status, dict):
        lifecycle = status.get("lifecycle") if lifecycle is None else lifecycle
        scheduled_wait = status.get("scheduled_wait") if scheduled_wait is None else scheduled_wait
        if status.get("paused"):
            return "paused"
        status = status.get("status")
    if status == "paused":
        return "paused"
    owed = (card or {}).get("owed") if owed is None else owed
    if status in ("needs_you", "needs-you", "halted", "attention") or dan_owed(owed):
        return "needs_you"
    if unjudged or status in (None, "UNKNOWN", "unknown", "unjudged"):
        return "unjudged"
    if status == "running":
        return "running"
    if status == "waiting":
        asked = (lifecycle or {}).get("seal_requested")
        return "needs_you" if isinstance(asked, dict) and not asked.get("fulfilled") else "running"
    if status in ("forgettable", "finished", "done", "sealed"):
        return "forgettable"
    return "unjudged"


# @beacon[
#   id=program-cards@group,
#   slice_labels=opc-basic,opc-pane,opc-cards-reports,
#   kind=ast,
#   comment=The sole five-group card rule over canonical lifecycle, pause and current Result. Only open typed Owed rows containing Dan trigger Needs you; an idle unfulfilled seal request without a current Result needs attention before the quiet fallback (respecting Dan-owned Owed and Keep) while terminal done with nothing Dan-owed stays forgettable even while its passive Seal request waits.,
# ]
def group(card, *, live, quiet_since, sealed, mark, pause=None) -> tuple[str, str]:
    """Return (stable group key, reason); quiet_since is epoch seconds or None.

    `pause` is Program Core's pause for the program (``meta.program(p).pause``, as ``pauses`` reads it; None: never
    paused, or not read paused): in force, the program is Paused, reason 'paused since Dec 5' (and, while its card's
    current Result is a halt, ' · halted · ‹question›': the question waits on its card), whatever its card, liveness,
    Owed or Keep say; a stopped or a completed seal still outranks it. A pause Program Core cannot read
    (``{'unknown': why}``) is never read paused or unpaused: Not yet judged. Without a pause the answer is exactly
    as before it.

    `sealed` is the program's lifecycle, Program Core's one reading
    (engine.meta.rules.lifecycle over the seal index line and the card's typed
    seal request; `{sealed, seal_requested, …}`). A bare outcome ('completed',
    'stopped' or None; True still means completed) is read as a lifecycle with
    no request. A stopped seal goes to Finished and forgettable whatever the
    card says, unless Kept. A completed seal ends the liveness questions (R8):
    a superseded or missing Result is neither running nor stuck once sealed,
    while a current halt, Owed and Keep still outrank the seal. No card and
    quick done-without-Result fall back to unjudged only after the applicable
    Owed/Keep/completed-seal rules. A current done Result owing nothing reads
    'done; seal requested' while its typed seal request waits for a seal
    (else 'done; nothing owed'): the request is the Manager's act, never an
    Owed item. A current running Result is progress, not a stop: Owed, Keep
    and a completed seal still outrank it, and a Result older than resumed_at
    stays superseded; like no current Result, it turns stuck once the program
    is quiet past the grace. Unknown liveness never proves a death, and
    liveness never overrules a current done or halted Result.
    """
    life = sealed if isinstance(sealed, dict) else {'sealed': 'completed' if sealed is True else (sealed or None)}
    outcome = life.get('sealed')
    if outcome == 'stopped':
        return ('needs_you', 'kept') if mark == 'keep' else ('forgettable', 'sealed · stopped')
    sealed = outcome == 'completed'
    if pause and not sealed:                         # Dan's ⏸ (U03): a seal, stopped or completed, outranks it
        if pause.get('in_force'):
            return 'paused', _paused_reason(card, pause)
        if 'unknown' in pause:
            return 'unjudged', 'its pause cannot be read: ' + str(pause['unknown'])[:160]
    if not card or not card.get('purpose'):
        if mark == 'keep':
            return 'needs_you', 'kept'
        if sealed:
            return 'forgettable', 'sealed completed'
        return 'unjudged', 'no card'
    result = card.get('result')
    resumed = card.get('resumed_at')
    seen = card.get('state_seen') or {}
    done_without_result = (result is None and card.get('kind') == 'quick' and seen.get('value') == 'done'
                           and not (resumed and resumed > (seen.get('at') or 0)))
    now = _current(card)                             # None: no Result, or one a later resume superseded
    superseded = bool(result) and now is None
    asked = life.get('seal_requested')
    if not sealed and live is not True and now is None and isinstance(asked, dict) and not asked.get('fulfilled'):
        if dan_owed(card.get('owed')):
            return 'needs_you', 'owed'
        if mark == 'keep':
            return 'needs_you', 'kept'
        return 'needs_you', 'seal requested · awaiting seal'
    if not sealed and ((result is None and not done_without_result) or superseded):
        if live is False and quiet_since is not None and time.time() - quiet_since >= QUIET_GRACE:
            return 'needs_you', 'stuck'
        return 'running', 'resumed; previous Result superseded' if result else 'no result yet'
    if now == 'halted':                              # sealed completed: a superseded Result is no verdict
        question = seen.get('question') if seen.get('value') == 'halted' else None
        return 'needs_you', f'halted · {question}' if question else 'halted'
    owed = card.get('owed')
    if dan_owed(owed):
        return 'needs_you', 'owed'
    if mark == 'keep':
        return 'needs_you', 'kept'
    if now == 'done' and owed is not None and not dan_owed(owed):
        asked = life.get('seal_requested') or {}
        return 'forgettable', 'done; seal requested' if asked and not asked.get('fulfilled') else 'done; nothing owed'
    if sealed:
        return 'forgettable', 'sealed completed'
    if now == 'running':
        # Progress, not a verdict: a program quiet past the grace is stuck, as with no current Result.
        if live is False and quiet_since is not None and time.time() - quiet_since >= QUIET_GRACE:
            return 'needs_you', 'stuck'
        return 'running', 'running'
    return 'unjudged', 'done without a Result' if done_without_result else 'not yet judged'


async def _call(wf, family, verb, params):
    """No retries of a write; accept the shared client's JSON text replies."""
    from workflowy_invocation import WorkflowyToolError, tool_error
    answer = await wf.call(family, verb, params)
    if isinstance(answer, str):
        from oc_common import note_json
        answer = note_json(answer)
    err = tool_error(answer)
    if not isinstance(answer, dict) or err or answer.get('success') is False:
        raise WorkflowyToolError(f'{family}.{verb} failed: {answer}', error=err or None)
    return answer


async def _terrain(wf, root):
    # scry's cap is exported nodes, not bytes. Request all DIRECT children,
    # including completed/suppressed ones; never export grandchildren or use a
    # live Dock-vocabulary/metrics render. Root.note is exact semantic text.
    answer = await _call(wf, 'node', 'scry', {'root_handle': root, 'depth': 1,
                        'size_limit': 2**63 - 1, 'allow_anchor_dock': True})
    if not isinstance(answer.get('root'), dict) or not answer['root'].get('id'):
        raise RuntimeError('program root unavailable')
    if answer.get('export_root_children_status', 'complete') != 'complete':
        raise RuntimeError('program child inventory incomplete')
    return answer['root'], answer.get('children') or []


def _state(root, *, room=None, room_evidence=None):
    """Read Room's indexed kind only; an unread kind never overwrites the stored Card kind."""
    from oc_common import extract_yaml_block
    # Some cached root notes store their YAML with HTML-escaped quotes (&quot;).
    note = html.unescape(root.get('note') or '')
    kind = None
    match = _AP.search(root.get('name') or '')
    if match:
        # A named program's kind is Room's alone: an unknown or unreadable Room is never re-read from the note,
        # so a promoted full program cannot be taken for a quick one by its historical policy fence.
        try:
            if room_evidence is not None:
                kind = (room_evidence.programs_by_handle.get(f"[ap:{match.group(1)}]") or {}).get("kind")
            elif room is None:
                from engine.room import Room
                opened = Room.open()
                try:
                    kind = (opened.program(f"[ap:{match.group(1)}]", index_only=True).get("data") or {}).get("kind")
                finally:
                    opened.store.close()
            else:
                kind = (room.program(f"[ap:{match.group(1)}]", index_only=True).get("data") or {}).get("kind")
        except Exception:  # noqa: BLE001 — a named program with no Room answer is not quick
            kind = None
        if kind not in ("quick", "full"):
            kind = None
    else:
        block = extract_yaml_block(note, "policy") or {}
        policy = block.get("policy") if isinstance(block.get("policy"), dict) else None
        kind = ("quick" if isinstance(policy, dict) and str(policy.get("profile") or "").strip() == "quick"
                else "full")
    if kind != 'quick':
        return kind, None
    block = extract_yaml_block(note, "policy") or {}
    state = block.get("quick_state") if isinstance(block.get("quick_state"), dict) else None
    if state is None:
        state = (extract_yaml_block(note, "quick_state") or {}).get("quick_state")
    if not isinstance(state, dict):
        state = {}
    at = state.get('updated')
    if isinstance(at, str):
        try:
            at = _at(at)
        except ValueError:
            at = None
    elif isinstance(at, datetime):
        at = (at if at.tzinfo else at.replace(tzinfo=EASTERN)).timestamp()
    elif type(at) not in (int, float):
        at = None
    return 'quick', {'value': state.get('state'), 'question': state.get('question'), 'at': at}


def _identity(root):
    match = _AP.search(root.get('name') or '')
    if not match:
        raise ValueError('program root needs its existing AP-ID')
    return match.group(1)


async def _root_core(wf, root):
    # Ordinary AP/core callers already know the lock key. UUID callers learn it
    # from their necessary read, never from an extra resolver call.
    if isinstance(root, str) and _CORE.fullmatch(root):
        return core_of(root)
    identity, _ = await _terrain(wf, root)
    return _identity(identity)


def _public_parts(parts):
    """The local schema deliberately omits the prose-only revision reason."""
    result = deepcopy(parts)
    if result.get('purpose'):
        result['purpose'].pop('why', None)
    return result


def _retain_precision(parts, previous, modified=None, *, children=()):
    """Retain exact part clocks and report creation metadata without changing the note grammar.

    The report's own createdAt from the already loaded direct children wins;
    otherwise retain its known local created_at by ID. Missing metadata stays
    missing, never inferred from since, publication or the card's part stamp.
    """
    reports = parts.get('reports')
    if reports:
        known = {i['id']: i['created_at'] for i in ((previous or {}).get('reports') or {}).get('items', [])
                 if i.get('id') and i.get('created_at') is not None}
        for child in children:
            match, created = _AP.search(child.get('name') or ''), child.get('createdAt')
            if match and isinstance(created, (int, float)) and not isinstance(created, bool):
                try:
                    datetime.fromtimestamp(created, timezone.utc)
                except (ValueError, OverflowError, OSError):
                    continue
                known[match[1]] = created
        reports['items'] = [{**i, 'created_at': known[i['id']]} if i.get('id') in known else i
                            for i in reports.get('items', [])]
    # Normal sync must not round a script-written Result down to its display
    # minute and spuriously supersede it with a same-minute resume stamp.
    for key in PARTS:
        old, new = (previous or {}).get(key), parts.get(key)
        if key == 'reports':
            # Creation metadata is display data, not a change to the stamped note.
            old = {**old, 'items': [{k: v for k, v in i.items() if k != 'created_at'} for i in old.get('items', [])]} if old else old
            new_compare = {**new, 'items': [{k: v for k, v in i.items() if k != 'created_at'} for i in new.get('items', [])]} if new else new
        else:
            new_compare = new
        if old and new and _stamp(old['at']) == _stamp(new['at']):
            comparable = (('by', 'rev', 'text') if key == 'purpose' else
                          ('by', 'state', 'text') if key == 'result' else
                          ('by', 'why') if key == 'seal_request' else
                          ('by', 'items') if key in ('owed', 'reports') else ('by', 'text'))
            if all(old.get(k) == new_compare.get(k) for k in comparable):
                new['at'] = old['at']
                continue
        # When a changed part was written in the node's modification minute,
        # that same-snapshot clock recovers the sub-minute ordering (including
        # a Result acknowledged after resume but not yet published locally).
        if new and modified is not None and _stamp(modified) == _stamp(new['at']):
            new['at'] = modified
    return parts


# The card record's local-only sections (U04, [ap:06TT8A] §6.5; W4-B): the resume stamp and its kind, the Stop, the
# typed waits (a Docket decision, or one scheduled event) and the typed milestones. They live in the engine's
# prog_records (ProgRecords is their one writer); program-cards/CORE.json is the rebuildable Workflowy cache and never
# carries them, and nothing derives, drops or renders them, so the note grammar never sees them. Program Core reads
# them (engine.meta.rules.program_records); a legacy wait key is read only through rules.wait_anchor, never split here.
_LOCAL_KEYS = ('stop', 'waits', 'milestones', 'resumed_at', 'resumed_how')

_STORE_LOCK = threading.Lock()
_STORE_HELD: dict = {}          # this process's one writable engine Store (per resolved path); a CLI is short-lived


def _engine_store():
    """The engine's one writable Store for this process, opened on first use and kept.

    A short-lived CLI and a long-lived pane each hold one connection per path; a path change closes the previous one,
    so a long run holds at most one (never the descriptor growth a per-call Store.open() would leave behind)."""
    from engine.store import Store, default_path
    path = Path(default_path()).expanduser().resolve()
    with _STORE_LOCK:
        held = _STORE_HELD.get('store')
        if held is not None and _STORE_HELD.get('path') == str(path):
            return held
        if held is not None:
            held.close()
        store = Store.open(path)
        _STORE_HELD.update(path=str(path), store=store)
        return store


def _epoch(value, what, *, optional=False):
    """A time in epoch seconds: a finite int or float, or None when optional; ValueError otherwise."""
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{what} is epoch seconds, not {value!r}')
    return value


def _ending(value, what):
    """A positive ending record ``{at, why, ref}`` (§6.1), its why one of Program Core's five; ValueError otherwise."""
    from engine.meta import rules
    if not isinstance(value, dict) or value.get('why') not in rules.ENDINGS:
        raise ValueError(f'{what} is a positive ending {{at, why, ref}} whose why is one of '
                         f'{", ".join(rules.ENDINGS)}, not {value!r}')
    ref = value.get('ref')
    if ref is not None and not isinstance(ref, str):
        raise ValueError(f"{what}'s ref is a handle or None, not {ref!r}")
    return {'at': _epoch(value.get('at'), f"{what}'s at", optional=True), 'why': value['why'], 'ref': ref}


# @beacon[
#   id=program-cards@ProgramCards,
#   slice_labels=opc-basic,opc-pane,opc-data-map,opc-cards-reports,
#   kind=ast,
#   comment=Own atomic Card and Owed writes through CardsStore and fixed-count Room projections including home and secondary reports; load/all read SQLite only and accept an existing read-only Store or Room. write still scries the root (_terrain) and reads root-note quick_state YAML via _state plus parse_root and find_card, renders the Workflowy Card mirror, and publishes the compatibility program-cards/<CORE>.json mirror via _save; ProgRecords local sections and caller-bound Conductor holds are preserved.,
# ]
class ProgramCards:
    """One typed Card door; mirrors may fail without rolling back committed facts."""

    def __init__(self, folder=None, lock_dir=None, *, clock=time.time, warn=_warn):
        settings = oc_history_settings.load() if folder is None or lock_dir is None else None
        self.folder = Path(folder if folder is not None else settings.mark_path('cards'))
        self.lock_dir = Path(lock_dir if lock_dir is not None else settings.mark_lock('cards'))
        self.clock, self.warn = clock, warn
        self._cache = {}
        self._cache_lock = threading.Lock()

    def _require_hold(self, core, *, room_evidence=None):
        """Use the shared caller-bound fence before local or Workflowy writes, including a new root's card."""
        from conductor_fence import require_conductor_hold, conductor_program
        from engine.meta import calling_session
        if not calling_session():
            return  # Dan's CLI has no Conductor session to fence.
        if room_evidence is None:
            require_conductor_hold()
            return
        caller = room_evidence.sessions_by_id.get(calling_session()) or {}
        bound = conductor_program(dict(caller), caller.get("role"), caller.get("program"))
        if bound is None and ({caller.get("role"), caller.get("lifetime_class"), caller.get("kind")}
                              & {"conductor", "conductor_fork"}):
            bound = caller.get("program")
        if bound is not None:
            from app_room_hub import get_hub
            refusal = get_hub().conductor_hold_refusal(bound, calling_session())
            if refusal is not None:
                print(refusal, file=sys.stderr)
                raise SystemExit(5)

    def _path(self, core):
        return self.folder / f'{core_of(core)}.json'

    def _lock_fd(self, core):
        self.lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock_dir.chmod(0o700)
        fd = os.open(self.lock_dir / f'{core_of(core)}.lock', os.O_RDWR | os.O_CREAT, 0o600)
        os.fchmod(fd, 0o600)
        return fd

    @contextmanager
    def _locked(self, core):
        fd = self._lock_fd(core)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @asynccontextmanager
    async def _async_locked(self, core):
        fd = self._lock_fd(core)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(.01)
            yield
        finally:
            os.close(fd)

    def load(self, root, *, strict=False, store=None, room=None):
        """Read typed truth including secondary reports, precise clocks and local sections; never read JSON.

        When ``room`` is omitted and ``store`` is supplied (for example, the App Room Hub's already-open
        read-only engine Store), reuse that Store via ``Room.over(store)`` without opening a second reader.
        """
        from engine.room import Room
        core = core_of(root)
        opened = Room.open() if (room is None and store is None) else None
        room = room or (Room.over(store) if store is not None else opened)
        try:
            raw = room_data(room.card(f'[ap:{core}]'), missing=True)
            if raw is None:
                return None
            owed = room_items(room.owed(program=f'[ap:{core}]', limit=_ALL_ROWS))
            reports = room_items(room.reports(program=f'[ap:{core}]', include_also=True,
                                              include_briefs=True, limit=_ALL_ROWS))
            _Store, ProgRecords = self._store()
            card = {**typed_card(raw, owed=owed, reports=reports),
                    **ProgRecords.card_locals(room.store, f'[ap:{core}]')}
            return card if strict else display_card(card)
        finally:
            if opened is not None:
                opened.store.close()

    @staticmethod
    def _store():
        """The engine store's read and write entry points, imported here so a card read keeps import time light."""
        from engine.prog import ProgRecords
        from engine.store import Store
        return Store, ProgRecords

    def _local_sections(self, core, *, store=None):
        """The card record's local-only sections, read strictly from prog_records (fails closed before the cutover).

        On the App Room Hub's lap the caller supplies that lap's one read-only Store, so the card read never opens a
        reader of its own; a CLI call without a store reads through ``Store.reader()`` as before."""
        Store, ProgRecords = self._store()
        if store is not None:
            return ProgRecords.card_locals(store, f'[ap:{core_of(core)}]')
        with Store.reader() as reader:
            return ProgRecords.card_locals(reader, f'[ap:{core_of(core)}]')

    def _written_locals(self, core):
        """The same sections read from the one writable store this process holds (a write has just committed)."""
        _Store, ProgRecords = self._store()
        return ProgRecords.card_locals(_engine_store(), f'[ap:{core_of(core)}]')

    def _read_raw(self, root, *, strict=False):
        """Compatibility spelling for typed preservation reads; no legacy JSON authority remains."""
        return self.load(root, strict=True)

    def all(self, cores=None, *, store=None, room=None):
        """Read cards, owners, home and secondary reports, and local sections in fixed-count batches.

        When ``room`` is omitted and ``store`` is supplied (for example, the App Room Hub's already-open
        read-only engine Store), reuse that Store via ``Room.over(store)`` without opening a second reader.
        """
        from engine.room import Room
        opened = Room.open() if (room is None and store is None) else None
        room = room or (Room.over(store) if store is not None else opened)
        try:
            handles = None if cores is None else list(dict.fromkeys(f'[ap:{core_of(c)}]' for c in cores))
            rows = room_items(room.cards(programs=handles, limit=max(1, len(handles)))) if handles is not None else (
                room_items(room.program_cards(limit=_ALL_ROWS)))
            owed = {}
            for item in room_items(room.owed(limit=_ALL_ROWS)):
                owed.setdefault(item['program'], []).append(item)
            reports = index_reports(room_items(room.reports(include_briefs=True, limit=_ALL_ROWS)))
            _Store, ProgRecords = self._store()
            locals_many = ProgRecords.card_locals_many(room.store, [r['program'] for r in rows])
            return {core_of(r['program']): display_card({
                **typed_card(r, owed=owed.get(r['program'], []), reports=reports.get(r['program'], [])),
                **locals_many.get(r['program'], {})}) for r in rows}
        finally:
            if opened is not None:
                opened.store.close()

    def _save(self, card, *, local_sections=None):
        """Publish the rebuildable cache without any local-only section; return the same display view as load."""
        payload = {key: value for key, value in card.items() if key not in _LOCAL_KEYS}
        path = self._path(payload['core'])
        mark_files.publish(path, (json.dumps(payload, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
        with self._cache_lock:
            self._cache.pop(path, None)
        local = self._written_locals(payload['core']) if local_sections is None else local_sections
        return display_card({**payload, **local})

    @contextmanager
    def _local_write(self):
        """One ProgRecords write on this process's engine store; the local writers' public contract holds on refusal:
        ProgNotMigrated propagates unchanged, every other ProgError is the ValueError the old writers raised."""
        from engine.store import ProgError, ProgNotMigrated
        _Store, ProgRecords = self._store()
        engine = _engine_store()
        try:
            yield ProgRecords(engine, clock=self.clock), engine
        except ProgNotMigrated:
            raise
        except ProgError as error:
            raise ValueError(str(error)) from None

    def _record_view(self, core, raw):
        """The card record after a local write: the rebuildable cache merged with the fresh prog_records sections."""
        return display_card({**raw, **self._written_locals(core)})

    def _project(self, root, card, parts, previous, source, kind=None, *, room=None, room_evidence=None):
        core = _identity(root)
        observed_kind, state = _state(root, room=room, room_evidence=room_evidence)

        return {'schemaVersion': SCHEMA_VERSION, 'core': core, 'root': f'[ap:{core}]',
                'card': card['id'], 'title': program_title(root['name']), 'kind': kind or observed_kind,
                **_public_parts(parts), 'state_seen': state,
                'workflowy_modified': card.get('modifiedAt', card.get('modified')),
                'written_at': self.clock(), 'source': source}

    # @beacon[
    #   id=program-cards@ProgramCards.write,
    #   slice_labels=opc-basic,opc-pane,opc-cards-reports,
    #   kind=ast,
    #   comment=Scry root (_terrain) and read kind/quick_state via _state (root-note quick_state YAML feeds replace_parts state_seen on bare Result), commit Card and Owed mutations atomically in CardsStore under observed CAS, warn on oc_seal_status.parse_root, locate card via find_card before stored card_ap, render and node.export the Workflowy Card, publish the compatibility JSON mirror via _save, and notify oc_allocator_queue.card_done on quick done (swallowing errors into warnings).,
    # ]
    async def write(self, wf, root, *, by, purpose=None, progress=None, result=None, owed=None, state=None,
                    why='revised', kind=None, report_add=None, report=None, no_report=None, seal_request=None,
                    owed_close=None, expected_version=None):
        """The existing write door: one atomic Card and Owed commit, then one-way mirrors.

        A committed mutation survives a failed mirror. A retry discovers the same
        Card child or uses its committed AP, never blindly repeating capture.
        report_add is only the HTML door's notification of committed report facts.
        A failed compatibility-file publish carries a committed witness for the CLI.
        """
        from engine.prog.cards import CardsStore
        from engine.room import Room
        owed = None if owed is _UNSET else owed
        # Validate supplied text before ANY mutation (even lock-file creation).
        for label, value in (('Purpose', purpose), ('Result', result)):
            if value is not None:
                _text(value, label, self.warn)
        if progress is not None:
            _progress_text(progress, self.warn)
        if owed is not None:
            owed = structured_owed(owed, warn=self.warn)
        if seal_request is not None and not _clears(seal_request):
            _seal_why(seal_request, self.warn)
        _report_flags(result, report, no_report)
        if report_add is not None:
            _report_add(report_add)
        # The migration gate precedes every Workflowy call, including UUID discovery.
        gate = Room.open()
        try:
            CardsStore.require_migrated(gate.store)
        finally:
            gate.store.close()
        core = await _root_core(wf, root)
        self._require_hold(core)
        async with self._async_locked(core):
            previous = self.load(core, strict=True)
            identity, children = await _terrain(wf, f'[ap:{core}]')
            observed_kind, seen = _state(identity, room=getattr(wf, '_state_room', None))
            parts = {key: deepcopy((previous or {}).get(key)) for key in PARTS}
            prior_result = (previous or {}).get('result') or {}
            # report_add does not write or resurrect report facts. The report door
            # has already committed ReportsStore before asking for a Card mirror.
            if (previous and progress is not None and purpose is None and result is None and owed is None
                    and report_add is None and seal_request is None and not owed_close
                    and (parts.get('progress') or {}).get('text') == _progress_text(progress, lambda _: None)):
                return display_card(previous)
            stamp = self.clock()
            try:
                updated = replace_parts(parts, by=by, at=stamp, purpose=purpose, progress=progress,
                                        result=result, owed=owed, state=state, state_seen=seen, why=why,
                                        warn=lambda _: None,  # advice was already emitted once above
                                        report=report, no_report=no_report,
                                        seal_request=seal_request)
            except ValueError as error:  # the done rule's refusal names this program's root
                raise ValueError(str(error).replace('[ap:‹ROOT›]', f'[ap:{core}]')) from None
            values = {}
            for key, supplied in (('purpose', purpose), ('progress', progress), ('result', result)):
                if supplied is not None or (key == 'progress' and result is not None
                                            and (updated.get('result') or {}).get('state') == 'done'):
                    part = updated[key]
                    for field in ('text', 'at', 'by'):
                        values[f'{key}_{field}'] = part[field]
                    if key == 'purpose':
                        values.update(purpose_rev=part['rev'],
                                      purpose_why=('initial' if part['rev'] == 1 else
                                                   why if why in ('initial', 'steered', 'discovery', 'backfill')
                                                   else 'steered'))
                    elif key == 'result':
                        # Store caller text and explicit report references, never parse
                        # the rendered HTML report line back into fields.
                        values.update(result_text=result.strip(), result_state=part['state'],
                                      result_report_ap=f'[ap:{core_of(report)}]' if report is not None else None,
                                      result_no_report_reason=' '.join(no_report.split()) if no_report else None)
            if seal_request is not None:
                values['seal_request'] = updated['seal_request']
            engine = _engine_store()
            writer = CardsStore(engine, clock=self.clock)
            current_owed = {i['owed_id']: i for i in ((previous or {}).get('owed') or {}).get('items', [])}
            clear_open_owed, owed_puts, owed_closes = [], [], []
            # A non-empty update upserts named rows only. Only explicit clear
            # closes every open item; omitting Owed never closes anything.
            if owed == []:
                for item in current_owed.values():
                    if item['state'] == 'open':
                        clear_open_owed.append({'owed_id': item['owed_id'], 'expected_version': item['version']})
                        current_owed[item['owed_id']] = {**item, 'version': item['version'] + 1}
            else:
                supplied_items = (updated.get('owed') or {}).get('items', []) if (
                    owed is not None or updated.get('owed') != parts.get('owed')) else []
                for item in supplied_items:
                    old = current_owed.get(item['owed_id'])
                    owed_puts.append(dict(
                        owed_id=item['owed_id'], action_kind=item['action_kind'], text=item['text'],
                        state=item['state'], owners=item['owners'], urgency=item.get('urgency', 'batch'),
                        source_ref=item.get('source_ref'), expected_version=item.get('version', (old or {}).get('version'))))
                    current_owed[item['owed_id']] = {**item, 'version': (old or {}).get('version', 0) + 1}
            for closing in owed_close or ():
                item_id = closing['owed_id'] if isinstance(closing, dict) else closing
                old = current_owed.get(item_id)
                owed_closes.append({
                    'owed_id': item_id,
                    'expected_version': closing.get('version', (old or {}).get('version'))
                    if isinstance(closing, dict) else (old or {}).get('version')})
            stored = writer.commit_card(
                f'[ap:{core}]', kind=kind or observed_kind or (previous or {}).get('kind') or 'full',
                updated_at=stamp, expected_version=expected_version if expected_version is not None
                else (previous or {}).get('version'), clear_open_owed=clear_open_owed,
                owed_puts=owed_puts, owed_closes=owed_closes, **values)
            committed = self.load(core, strict=True)
            from oc_seal_status import parse_root
            problem = parse_root(identity.get('note'))['identity_error']
            if problem:
                self.warn(f'{identity.get("name") or root}: {problem}; the card is still written, but this root '
                          f'cannot be sealed. Check it with oc.sh records_check "[ap:{core}]".')
            note = render_note(committed)
            found = find_card(children, warn=self.warn)
            if found is None and stored.get('card_ap'):
                # A prior acknowledged capture may not yet be in the export
                # cache. Its committed identity is sufficient to edit it.
                found = {'id': stored['card_ap']}
            if found:
                await wf.read_note(found['id'])  # live edit basis only, never card truth
                await _call(wf, 'node', 'edit', {'node_handle': found['id'],
                            'name': f'📇 Card · {program_title(identity["name"])}', 'note': note, 'diff': 'none'})
            else:
                reply = await _call(wf, 'anchor', 'point.capture', {'parent_handle': identity['id'],
                                    'name': f'📇 Card · {program_title(identity["name"])}',
                                    'content': note, 'tags': [CARD_TAG], 'ap_id': 'auto', 'record_kind': 'card'})
                ids = (reply.get('detail') or {}).get('root_node_ids') or []
                if not ids:
                    raise RuntimeError('card capture acknowledged without its node id')
                found = {'id': ids[0]}
                # The capture's acknowledged AP is committed before move/export,
                # so a later failure cannot turn a retry into a second capture.
                assigned = (reply.get('detail') or {}).get('ap_id') or reply.get('ap_id')
                if not assigned:
                    name, _note = await wf.read_note(found['id'])
                    ap = _AP.search(name)
                    assigned = f'[ap:{ap[1]}]' if ap else None
                if assigned:
                    stored = writer.upsert_card(stored['program'], kind=stored['kind'], card_ap=assigned,
                                                updated_at=stamp, expected_version=stored['version'])
            if children and children[0]['id'] != found['id']:
                await _call(wf, 'node', 'move', {'node_handle': found['id'],
                            'parent_handle': identity['id'], 'position': 'top'})
            # Export only the card (normally a leaf), for same-snapshot exact
            # note+modifiedAt. This never exports the program's records/history.
            reply = await _call(wf, 'node', 'export', {'node_handle': found['id']})
            record = next((n for n in reply.get('nodes', []) if n['id'] == found['id'] or (
                stored.get('card_ap') and (match := _AP.search(n.get('name') or ''))
                and f'[ap:{match[1]}]' == stored['card_ap'])), None)
            if record is None:
                raise RuntimeError('Card mirror snapshot unavailable; typed truth is committed')
            match = _AP.search(record.get('name') or '')
            card_ap = f'[ap:{match[1]}]' if match else stored.get('card_ap')
            import hashlib
            digest = hashlib.sha256(note.encode('utf-8')).hexdigest()
            writer.upsert_card(stored['program'], kind=stored['kind'], card_ap=card_ap,
                               last_rendered_sha256=digest, updated_at=stamp, expected_version=stored['version'])
            try:
                card = self._save(self.load(core, strict=True))
            except OSError as error:
                # The CLI may recover this disposable projection from typed
                # truth. A pre-commit read/transport failure must never acquire
                # the same successful-write acknowledgement.
                error.card_committed = True
                raise
            was_done = _current_done(prior_result, (previous or {}).get('resumed_at'))
            if card['kind'] == 'quick' and (card.get('result') or {}).get('state') == 'done' and not was_done:
                try:
                    from oc_allocator_queue import card_done
                    card_done(card['root'])
                except Exception as error:
                    self.warn(f"allocator queue removal was not started for {card['root']}: {error}")
            return card

    # @beacon[
    #   id=program-cards@ProgramCards.sync,
    #   slice_labels=opc-basic,opc-pane,
    #   kind=ast,
    #   comment=Read typed Card truth without Workflowy or JSON hydration; sync and fresh retain their caller signatures (including Hub room_evidence) without opening an extra Store reader or importing hand-edited mirrors.,
    # ]
    async def sync(self, wf, root, *, source='sync', room_evidence=None):
        """Read-only typed refresh; Workflowy is a mirror, not a hydration source."""
        if source not in ('sync', 'fresh'):
            raise ValueError('sync source must be sync or fresh')
        core = await _root_core(wf, root)
        if room_evidence is not None and hasattr(room_evidence, 'cards_by_program'):
            prior = room_evidence.cards_by_program.get(core)
            return None if prior is None else json.loads(json.dumps(prior, default=lambda x: dict(x)))
        return self.load(core)

    # @beacon[
    #   id=program-cards@ProgramCards.resume,
    #   slice_labels=opc-basic,opc-pane,
    #   kind=ast,
    #   comment=Verify a bound Conductor's Room hold, then stamp accepted resume or delivery in prog_records through ProgRecords.record_resume with ProgramCards' exact monotonic rule (an older stamp never relabels a newer one, a delivery at the same instant never undoes an accepted resume); no program flock, no JSON write, no Workflowy call, and the other local sections are untouched.,
    # ]
    def resume(self, root, *, at=None, halted_only=False):
        """Local-only: the record after the stamp (the shared display view), or None when the program has no card
        record. It stamps exactly when it did before U04 and says how the stamp came (resumed_how, §6.5): delivery
        for halted_only (a delivered steer), accepted otherwise. The kind describes the stamp resumed_at holds: an
        older stamp never relabels a newer one, and a delivery at the same instant never undoes an accepted resume.
        Stop, waits and milestones are untouched. The write is one prog_records transaction, never a card flock."""
        core = core_of(root)
        self._require_hold(core)
        raw = self._read_raw(core, strict=True)
        if raw is None:
            return None
        if halted_only and _current({**raw, **self._local_sections(core)}) != 'halted':
            return None
        at = self.clock() if at is None else at
        with self._local_write() as (records, _store):
            records.record_resume(f'[ap:{core}]', at=at, how='delivery' if halted_only else 'accepted')
        return self._record_view(core, raw)

    # @beacon[
    #   id=program-cards@ProgramCards.stop,
    #   slice_labels=opc-basic,opc-pane,opc-desk-delivery,
    #   kind=ast,
    #   comment=Verify a bound Conductor's Room hold, then record a turn-end stop episode in prog_records through ProgRecords.record_stop, which keeps the exact episode anchor, mixed-anchor refusal, idempotent counting and the matching open waits' anchor update in the same prog transaction. No program flock and no JSON write; the engine watch stays the caller and Workflowy is untouched.,
    # ]
    def stop(self, root, *, at, identity, since, by, close=None):
        """Local-only (§6.5): the record after the stop (the shared display view), or None when the program has no card
        record. ``identity``: the turn end's open wait ids, each a legacy key already keyed at the episode's anchor (the
        caller re-keys through rules.reanchor) or a decision id exactly as the Docket issued it; ``since``: when the halt
        began, None when unknown; ``close``: the open episode's derived ending (finish_records'), which closes it first
        so that this stop opens a new episode. ``by`` names the caller; a Stop records no writer (§6.1). ValueError, with
        nothing written: an empty identity, an id that is not a non-empty string, a malformed legacy key, mixed anchors,
        a time that is not epoch seconds, or a close that is not a positive ending. One prog_records transaction, never
        a card flock."""
        from engine.meta import rules
        core = core_of(root)
        self._require_hold(core)
        at, since = _epoch(at, "a stop's turn end"), _epoch(since, "a stop's since", optional=True)
        if at < 0:
            raise ValueError(f"a stop's turn end is a non-negative epoch second, not {at!r}")
        if isinstance(identity, (str, bytes, dict)) or not isinstance(identity, (list, tuple, set, frozenset)):
            raise ValueError(f"a stop's identity is a list of open wait ids, not {identity!r}")
        if not identity:
            raise ValueError('a stop needs the open wait ids it stops on: an empty identity is refused')
        if not all(isinstance(wid, str) and wid.strip() for wid in identity):
            raise ValueError(f"every id in a stop's identity is a non-empty string: {list(identity)!r}")
        anchors = {wid: rules.wait_anchor(wid) for wid in identity}   # a legacy key's anchor; None for a decision id
        ended = None if close is None else _ending(close, "a stop's close")
        raw = self._read_raw(core, strict=True)
        if raw is None:
            return None
        with self._local_write() as (records, _store):
            records.record_stop(f'[ap:{core}]', at=at, identity=sorted(anchors), since=since, by=by, close=ended)
        return self._record_view(core, raw)

    # @beacon[
    #   id=program-cards@ProgramCards.scheduled_wait,
    #   slice_labels=opc-basic,opc-pane,opc-desk-delivery,
    #   kind=ast,
    #   comment=Schedule or clear the program's one-shot scheduled wait by delegating strictly to typed_wait(wait_kind='scheduled_event'): --until sets it and --clear ends it, so the wait row and its prog-wait wake commit in ONE atomic ("prog","msg") transaction inside ProgRecords, with no program flock and no JSON write.,
    # ]
    def scheduled_wait(self, root, *, until=None, why=None, clear=False, by=None):
        """Local-only: set (``until``, epoch seconds) or clear this program's scheduled-event wait. → the card record
        after the change. A thin delegation so every caller passes through typed_wait's one atomic path."""
        return self.typed_wait(root, wait_kind='scheduled_event', until=until, reason=why, clear=clear, by=by)

    # @beacon[
    #   id=program-cards@ProgramCards.typed_wait,
    #   slice_labels=opc-basic,opc-pane,opc-desk-delivery,
    #   kind=ast,
    #   comment=Verify a bound Conductor's Room hold, then write one typed wait in prog_records: a Docket decision through ProgRecords.upsert_decision_wait (immutable conversion provenance, exact restatements write nothing, an ended wait is never reopened) or, with wait_kind='scheduled_event'/--until/--clear, the scheduled wait and its prog-wait wake in ONE ("prog","msg") transaction. No program flock, no JSON write, Workflowy untouched.,
    # ]
    def typed_wait(self, root, *, decision=None, ref=None, since=None, by=None, from_key=None, ended=None,
                   wait_kind='decision', until=None, reason=None, why=None, clear=False, wait_id=None):
        """Local-only (§6.5): the record after the upsert (the shared display view). A decision wait is the default:
        ``ref`` is its page, ``since`` the Docket's own time, ``from_key`` the legacy key it converts (§6.10) and
        ``ended`` its positive ending record; ``by`` names the caller (a Wait records no writer, §6.1). ValueError, with
        nothing written: no card record; an empty decision, or a legacy wait key as one; a from_key that is not a legacy
        key; an ending outside the five reasons; reopening an ended wait; changing from once set.

        ``wait_kind='scheduled_event'`` (or a supplied ``until``/``clear``) is the one-shot scheduled wait instead:
        ``until`` (epoch seconds) sets it with ``reason`` and an optional ``wait_id``, ``clear`` ends every open one.
        The wait row and its ``prog-wait:{program}:{wait_id}`` wake commit in ONE atomic ("prog", "msg")
        transaction; a pre-cutover mailbox fails closed (MailNotLive) and an unmigrated store (ProgNotMigrated)."""
        core = core_of(root)
        self._require_hold(core)
        if wait_kind == 'scheduled_event' or clear or until is not None:
            return self._scheduled_wait(core, root=root, until=until, reason=reason if reason is not None else why,
                                        clear=clear, by=by or 'oc_card', ref=ref, wait_id=wait_id)
        from engine.meta import rules
        if not isinstance(decision, str) or not decision.strip() or decision.startswith('w:'):
            raise ValueError(f"a typed wait's decision is a decision id the Docket issued, never empty or a legacy "
                             f"wait key: {decision!r}")
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError(f"a typed wait's ref is its decision's page, not {ref!r}")
        since, taken = _epoch(since, "a typed wait's since"), None
        if from_key is not None:
            try:
                taken = rules.wait_anchor(from_key)
            except ValueError:
                taken = None
            if taken is None:
                raise ValueError(f'from_key is the legacy wait key a decision converts, not {from_key!r}')
        ending = None if ended is None else _ending(ended, "a typed wait's ending")
        raw = self._read_raw(core, strict=True)
        if raw is None:
            raise ValueError(f'{root}: no card record, so no typed wait is written')
        with self._local_write() as (records, _store):
            records.upsert_decision_wait(f'[ap:{core}]', decision=decision, ref=ref, since=since, by=by,
                                         from_key=from_key, ended=ending)
        return self._record_view(core, raw)

    def _scheduled_wait(self, core, *, root, until, reason, clear, by, ref, wait_id):
        """One scheduled-event wait set or cleared through ProgRecords' atomic ("prog", "msg") transaction."""
        prog = f'[ap:{core}]'
        raw = self._read_raw(core, strict=True)
        if raw is None:
            raise ValueError(f'{root}: no card record, so no scheduled wait is written')
        if not clear and until is None:
            raise ValueError('a scheduled wait needs --until or --clear')
        due = None if clear else _epoch(until, "a scheduled wait's until")
        with self._local_write() as (records, store):
            from engine.msg import Mail
            from engine.seats import Seats
            records.require_migrated()          # fail closed before the mailbox is even read
            mail = Mail(store, Seats(store), clock=self.clock)
            mail.require_live()                 # no msg schema reads pre-cutover: MailNotLive, nothing written
            records.mail = mail
            if clear:
                records.clear_scheduled_wait(prog, by=by, now=self.clock())
            else:
                records.set_scheduled_wait(prog, until=due, reason=reason or '', by=by, ref=ref,
                                           wait_id=wait_id, now=self.clock())
        return self._record_view(core, raw)

    # @beacon[
    #   id=program-cards@ProgramCards.milestone,
    #   slice_labels=opc-basic,opc-pane,
    #   kind=ast,
    #   comment=Verify a bound Conductor's Room hold, then append typed milestone evidence in prog_records through ProgRecords.record_milestone: the five-part evidence identity is content-addressed, so an exact restatement writes nothing. No program flock, no JSON write, and Workflowy is untouched.,
    # ]
    def milestone(self, root, *, name, on, at, record, by, revision=None):
        """Local-only (§6.5): the record after the append (the shared display view). ValueError, with nothing written:
        no card record; an empty name or by; a record that is not an [ap:CORE] handle; an at that is not epoch seconds;
        an on that is not text or None; a revision that is not an integer or None."""
        core = core_of(root)
        self._require_hold(core)
        for label, value in (('name', name), ('by', by)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'a milestone needs its {label}, not {value!r}')
        if not isinstance(record, str) or not _AP.fullmatch(record):
            raise ValueError(f"a milestone's record is its evidence's [ap:CORE] handle, not {record!r}")
        at = _epoch(at, "a milestone's at")
        if on is not None and not isinstance(on, str):
            raise ValueError(f"a milestone's on is text or None, not {on!r}")
        if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int)):
            raise ValueError(f"a milestone's revision is an integer or None, not {revision!r}")
        raw = self._read_raw(core, strict=True)
        if raw is None:
            raise ValueError(f'{root}: no card record, so no milestone is written')
        with self._local_write() as (records, _store):
            records.record_milestone(f'[ap:{core}]', name=name, on=on, at=at, record=record, by=by,
                                     revision=revision)
        return self._record_view(core, raw)
