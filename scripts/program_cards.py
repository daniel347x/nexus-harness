"""The shared v1 program-card contract (CLI and pane; no runtime/liveness reads).

Workflowy owns the text and ``program-cards/CORE.json`` is only its rebuildable
cache. ProgramCards.write is the text-writing door's plumbing and sync heals that
cache. The local record lives in the engine's ``prog_records`` (W4-B, one
recoverable SQLite store): resume's stamp (resumed_at, and how it came:
resumed_how), the Stop, the typed waits (a Docket decision or one scheduled event)
and the typed milestones, read and written through ProgRecords and merged into
load/all so deleting the JSON cache loses none of them. An unmigrated store fails
closed (ProgNotMigrated) instead of answering from JSON. The card rule (group)
groups a program by its card, its lifecycle and its pause, each Program Core's
reading; pauses() is the callers' one read of the pause.
All times in JSON are epoch seconds; note stamps are Eastern, to the minute.
See docs/program-cards.md for the locked wire contract and consumer recipe.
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


def _owed(value):
    """Accept CLI repeatable strings or note-style lines; []/none means none."""
    lines = value.splitlines() if isinstance(value, str) else list(value)
    items = [re.sub(r'^\s*-\s*', '', line).strip() for line in lines if line.strip()]
    if len(items) == 1 and items[0].lower() == 'none':
        return []
    if any(not re.match(r'^(Dan|Manager):\s*\S', item) for item in items):
        raise ValueError('Owed is none, or items starting Dan: or Manager:')
    return items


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
#   slice_labels=opc-basic,opc-pane,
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
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Render the locked short card note in Purpose/Progress/Result/Seal/Reports/Owed order with Eastern minute stamps and its one closing line; absent parts remain absent, so a card with no Seal or Reports part renders exactly as before. The Seal part is stamped · requested above its why; Reports items render through report_line.,
# ]
def render_note(parts: dict) -> str:
    """Render only the card's parts, not local projection/state fields."""
    blocks = []
    for key in PARTS:
        part = parts.get(key)
        if part is None:
            continue
        heading = f'**{TITLES[key]}** · {_stamp(part["at"])} · {part["by"]}'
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
        text = (('\n'.join(f'- {item}' for item in part['items']) or 'none') if key == 'owed' else
                part['why'] if key == 'seal_request' else part['text'])
        blocks.append(f'{heading}\n\n{text}')
    return '\n\n'.join([*blocks, FOOTER])


# @beacon[
#   id=program-cards@replace_parts,
#   slice_labels=opc-basic,opc-pane,opc-html-report,
#   kind=ast,
#   comment=Replace supplied card parts with the existing done Progress fallback and writer limits. seal_request writes the typed Seal part (the program's request that the Manager seal it, one line, R8), 'none' withdraws it; never an Owed line. The HTML door's report_add retains ten newest report creations with optional exact creation metadata, preserves undated legacy lines and hand edits, and counts earlier reports. Landing still clears the Result's being-written mark without changing its stamp; report/no_report and the done rule keep their existing ownership.,
# ]
def replace_parts(parts: dict, *, by: str, at: float, purpose=None, progress=None, result=None,
                  owed=None, state=None, state_seen=None, why='revised', warn=_warn,
                  report_add=None, report=None, no_report=None, seal_request=None) -> dict:
    """Pure edit. None means omitted; owed='none' or [] explicitly clears Owed.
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
                owed = [f'Dan: answer — {question}']
            elif updated.get('owed') is None:
                owed = []
    if owed is not None:
        items = _owed(owed)
        _text('\n'.join(items) or 'none', 'Owed', warn)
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
#   comment=Program Core's pause for each of these programs it reads paused (U03 2UPBBM §5.4, the card rule's one source of pause=): one read of its index (overview(): every program's status), then program(p).pause for the paused ones only, never a fresh read, never the root note. → {core: pause} (since, by, via, why, ref, underlying; epoch seconds); Program Core unreadable → {} (no pause shown, never a guess; a pause written since the keeper's last pass shows at its next).,
# ]
def pauses(cores, *, meta=None) -> dict:
    """{core: Program Core's pause} for each of ``cores`` whose status Program Core's index reads ``paused`` (an
    in-force pause, with its ``underlying`` status), from ``meta`` (default: ``oc_meta.open_meta()``, the live store
    read-only); none asked, none read. Many programs at once, as [ap:2UPBBM] §5.4 says: ``overview()`` for their
    statuses, then ``program(p)`` for the paused. Program Core unreadable → {}."""
    def core(handle):
        try:
            return core_of(handle)
        except ValueError:
            return None
    wanted = {c for c in map(core, cores or ()) if c}
    if not wanted:
        return {}
    try:
        if meta is None:
            import oc_meta
            meta = oc_meta.open_meta()
        paused = [c.handle for c in meta.overview().programs if c.status == 'paused' and core(c.handle) in wanted]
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
#   slice_labels=opc-basic,opc-pane,opc-programs,
#   kind=ast,
#   comment=One action-group projection for Room program status and card obligations; paused needs_you and unjudged stay distinct from forgettable while unknown work never becomes finished.,
# ]
def surface_group(status, *, card=None, owed=None, unjudged=False) -> str:
    """Project a canonical status, preserving obligations and unknown judgment."""
    if isinstance(status, dict):
        if status.get("paused"):
            return "paused"
        status = status.get("status")
    if status == "paused":
        return "paused"
    owed = (card or {}).get("owed") if owed is None else owed
    if status in ("needs_you", "needs-you", "halted", "attention") or (
            owed.get("items") if isinstance(owed, dict) else owed):
        return "needs_you"
    if unjudged or status in (None, "UNKNOWN", "unknown", "unjudged"):
        return "unjudged"
    if status == "running":
        return "running"
    if status in ("forgettable", "finished", "done", "sealed"):
        return "forgettable"
    return "unjudged"


# @beacon[
#   id=program-cards@group,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=The sole five-group rule, reading Program Core's one reading (R8 e of R8L9XH): the lifecycle (engine.meta.rules.lifecycle: the seal's outcome and the card's typed seal request), its pause (pause=, every caller passing meta.program(p).pause, U03 2UPBBM §6.8) and the card's current Result (rules.result_now). A stopped seal is Dan's answer (forgettable unless kept); a pause in force is the group Paused (reason paused since …, with a halted card's question), outranking halt/Owed/Keep/done but never a stopped or completed seal; a completed seal ends the liveness questions (no stuck, no superseded or missing Result read as running), while halt/Owed/Keep still outrank it; otherwise resumed/no-current Results use the ten-minute quiet grace, then halt/Owed/Keep/done/completed seal outrank a current running Result and unjudged fallbacks; a done card owing nothing whose seal request no seal has fulfilled reads forgettable · done; seal requested (the Manager's act, not Dan's obligation); a current running Result is progress not a stop and keeps the quiet-grace stuck check, and liveness never overrides a current done/halted verdict.,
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
    if not sealed and ((result is None and not done_without_result) or superseded):
        if live is False and quiet_since is not None and time.time() - quiet_since >= QUIET_GRACE:
            return 'needs_you', 'stuck'
        return 'running', 'resumed; previous Result superseded' if result else 'no result yet'
    if now == 'halted':                              # sealed completed: a superseded Result is no verdict
        question = seen.get('question') if seen.get('value') == 'halted' else None
        return 'needs_you', f'halted · {question}' if question else 'halted'
    owed = card.get('owed')
    if owed and owed.get('items'):
        return 'needs_you', 'owed'
    if mark == 'keep':
        return 'needs_you', 'kept'
    if now == 'done' and owed is not None and not owed.get('items'):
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


def _state(root, *, room=None):
    from oc_common import extract_yaml_block
    # Some cached root notes store their YAML with HTML-escaped quotes (&quot;).
    note = html.unescape(root.get('note') or '')
    kind = None
    match = _AP.search(root.get('name') or '')
    if match:
        # A named program's kind is Room's alone: an unknown or unreadable Room is never re-read from the note,
        # so a promoted full program cannot be taken for a quick one by its historical policy fence.
        try:
            if room is None:
                from engine.room import Room
                opened = Room.open()
                try:
                    kind = (opened.program(f"[ap:{match.group(1)}]").get("data") or {}).get("kind")
                finally:
                    opened.store.close()
            else:
                kind = (room.program(f"[ap:{match.group(1)}]").get("data") or {}).get("kind")
        except Exception:  # noqa: BLE001 — a named program with no Room answer is not quick
            kind = None
        if kind not in ("quick", "full"):
            kind = "full"
    else:
        block = extract_yaml_block(note, "policy") or {}
        policy = block.get("policy") if isinstance(block.get("policy"), dict) else None
        kind = ("quick" if isinstance(policy, dict) and str(policy.get("profile") or "").strip() == "quick"
                else "full")
    if kind != 'quick':
        return 'full', None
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
#   slice_labels=opc-basic,opc-pane,opc-data-map,
#   kind=ast,
#   comment=One per-program projection over the rebuildable Workflowy cache (program-cards/CORE.json) and the engine's prog_records: every local-only section (stop · waits · milestones · resumed_at/resumed_how) is read and written there through ProgRecords and merged on load/all, so deleting the cache loses none of them, and an unmigrated store fails closed ProgNotMigrated. write/sync hold the WSL lock only around Workflowy read/edit/sync and the stripped cache publish; the local writers take no program flock. A bound Conductor's Room hold is checked before local or Workflowy writes, including a new root's card; preserve strict previous-card reads, verified atomic publication and cache-only healing. Cheap display reads never persist a view; no polling or private liveness verdict.,
# ]
class ProgramCards:
    """Shared store. wf has the existing async call/read_note client interface.

    Local methods use CORE/[ap:CORE]; write/sync also accept a root UUID. The
    folder and lock_dir default together through the one settings loader to the
    Library cards folder and its WSL lock folder. program-cards/CORE.json is the
    rebuildable Workflowy cache only: the local-only sections live in the engine's
    prog_records (W4-B), and load/all merge them back. write/sync read strictly and
    publish atomically with read-back; failed preservation is an I/O failure, not an
    absent card. E: mode bits are never asserted.
    """

    def __init__(self, folder=None, lock_dir=None, *, clock=time.time, warn=_warn):
        settings = oc_history_settings.load() if folder is None or lock_dir is None else None
        self.folder = Path(folder if folder is not None else settings.mark_path('cards'))
        self.lock_dir = Path(lock_dir if lock_dir is not None else settings.mark_lock('cards'))
        self.clock, self.warn = clock, warn
        self._cache = {}
        self._cache_lock = threading.Lock()

    def _require_hold(self, core):
        """Use the shared caller-bound fence before local or Workflowy writes, including a new root's card."""
        from conductor_fence import require_conductor_hold
        from engine.meta import calling_session
        if not calling_session():
            return  # Dan's CLI has no Conductor session to fence.
        require_conductor_hold()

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

    def load(self, root, *, strict=False):
        """Return display_card, or strict raw parts for preservation; I/O failures propagate strictly.

        The rebuildable Workflowy cache is merged with prog_records' local-only sections, so the answer is the whole
        card record: deleting program-cards/CORE.json loses none of them. An unmigrated store fails closed
        (ProgNotMigrated) — never an empty section and never a JSON fallback.
        """
        core = core_of(root)
        local = self._local_sections(core)
        raw = self._read_raw(core, strict=strict)
        if raw is None:
            return None
        merged = {**raw, **local}
        return deepcopy(merged) if strict else display_card(merged)

    @staticmethod
    def _store():
        """The engine store's read and write entry points, imported here so a card read keeps import time light."""
        from engine.prog import ProgRecords
        from engine.store import Store
        return Store, ProgRecords

    def _local_sections(self, core):
        """The card record's local-only sections, read strictly from prog_records (fails closed before the cutover)."""
        Store, ProgRecords = self._store()
        with Store.reader() as reader:
            return ProgRecords.card_locals(reader, f'[ap:{core_of(core)}]')

    def _written_locals(self, core):
        """The same sections read from the one writable store this process holds (a write has just committed)."""
        _Store, ProgRecords = self._store()
        return ProgRecords.card_locals(_engine_store(), f'[ap:{core_of(core)}]')

    def _read_raw(self, root, *, strict=False):
        """The rebuildable Workflowy cache alone: the raw local record with every local-only section stripped.

        A legacy file that still carries one of them is read without it, never as a fallback. I/O failures propagate
        exactly as load's did: unreadable raises under a strict read and preserves the exact bytes; unparseable is
        copied aside.
        """
        path = self._path(root)
        with self._cache_lock:
            try:
                stat = path.stat()
                stamp = stat.st_mtime_ns, stat.st_size, stat.st_ino
                cached = self._cache.get(path)
            except OSError as error:
                self._cache.pop(path, None)
                if strict and not isinstance(error, FileNotFoundError):
                    raise
                return None
            if strict or cached is None or cached[0] != stamp:
                state, card, error = mark_files.read_document(path)
                if strict and state == 'unreadable':
                    raise error
                if strict and state == 'unparseable':
                    mark_files.preserve_unreadable(path)
                if state != 'ok' or not isinstance(card, dict):
                    self._cache.pop(path, None)
                    return None
                self._cache[path] = stamp, card
            card = self._cache[path][1]
        return {key: deepcopy(value) for key, value in card.items() if key not in _LOCAL_KEYS}

    def all(self, cores=None):
        """Local only; callers normally select their program stars first.

        One read of prog_records for every asked program, then each rebuildable cache file; a program with no cache
        file stays absent exactly as before, and an unmigrated store fails closed before any file is read.
        """
        if cores is None:
            cores = [p.stem for p in self.folder.glob('*.json') if re.fullmatch(r'[A-Z0-9]{6}\.json', p.name)]
        Store, ProgRecords = self._store()
        handles = [f'[ap:{core_of(core)}]' for core in cores]
        with Store.reader() as reader:
            batch = ProgRecords.card_locals_many(reader, handles)
        found = {}
        for core, handle in zip(cores, handles):
            raw = self._read_raw(core)
            if raw is not None:
                found[core_of(core)] = display_card({**raw, **batch.get(handle, {})})
        return found

    def _save(self, card):
        """Publish the rebuildable cache without any local-only section; return the same display view as load."""
        payload = {key: value for key, value in card.items() if key not in _LOCAL_KEYS}
        path = self._path(payload['core'])
        mark_files.publish(path, (json.dumps(payload, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
        with self._cache_lock:
            self._cache.pop(path, None)
        return display_card({**payload, **self._written_locals(payload['core'])})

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

    def _project(self, root, card, parts, previous, source, kind=None, *, room=None):
        core = _identity(root)
        observed_kind, state = _state(root, room=room)

        return {'schemaVersion': SCHEMA_VERSION, 'core': core, 'root': f'[ap:{core}]',
                'card': card['id'], 'title': program_title(root['name']), 'kind': kind or observed_kind,
                **_public_parts(parts), 'state_seen': state,
                'workflowy_modified': card.get('modifiedAt', card.get('modified')),
                'written_at': self.clock(), 'source': source}

    # @beacon[
    #   id=program-cards@ProgramCards.write,
    #   slice_labels=opc-basic,opc-pane,
    #   kind=ast,
    #   comment=Verify a bound Conductor's Room hold before lock or card writes; then preserve raw part clocks and report metadata under the existing program flock and publish the rebuildable cache with no local-only section (prog_records owns stop, waits, milestones and the resume stamp). Births retain ap_id auto and record_kind card while progress-only healing and quick-done queue removal stay unchanged.,
    # ]
    async def write(self, wf, root, *, by, purpose=None, progress=None, result=None, owed=None, state=None,
                    why='revised', kind=None, report_add=None, report=None, no_report=None, seal_request=None):
        """Plumbing for oc.sh card, oc.sh html and births; new cards carry an AP-ID and record_kind card.

        A strict previous-card read precedes all Workflowy mutation. A failure
        after a Workflowy acknowledgement is healed by sync, never by
        blindly repeating create. Untouched parts retain their precise local
        clocks. Supplied parts can repair their own damaged stamp syntax. Owed
        can be updated alone by the Manager. Unchanged progress-only text skips
        Workflowy writes and heals only a differing local projection.
        replace_parts stamps omitted Progress on done with a Result excerpt;
        display_card supplies the same fallback for readers without feeding
        derived parts into storage.
        Birth may pass kind='quick' before oc_quick has written the root policy.
        Only a current quick profile's transition to done starts the queue remover;
        it does not wait on that child or change the acknowledged card on failure.
        report_add is the HTML report door's (oc.sh html): a program with no card
        is refused as any new card without Purpose is. report/no_report end a
        Result with its report's line (replace_parts). Actual report creation
        metadata survives the live note reread in the existing local projection.
        A missing or malformed root identity warns here, before the card makes
        the root discoverable; it does not block a legacy card or invent a seed.
        seal_request='‹why›' writes the typed Seal part, 'none' withdraws it (R8).
        """
        # Validate supplied text before ANY mutation (even lock-file creation).
        for label, value in (('Purpose', purpose), ('Result', result)):
            if value is not None:
                _text(value, label, self.warn)
        if progress is not None:
            _progress_text(progress, self.warn)
        if owed is not None:
            _text('\n'.join(_owed(owed)) or 'none', 'Owed', self.warn)
        if seal_request is not None and not _clears(seal_request):
            _seal_why(seal_request, self.warn)
        _report_flags(result, report, no_report)
        if report_add is not None:
            _report_add(report_add)
        core = await _root_core(wf, root)
        self._require_hold(core)
        async with self._async_locked(core):
            identity, children = await _terrain(wf, f'[ap:{core}]')
            from oc_seal_status import parse_root
            problem = parse_root(identity.get('note'))['identity_error']
            previous = self.load(core, strict=True)
            found = find_card(children, warn=self.warn)
            parts = dict.fromkeys(PARTS)
            prior_result = (previous or {}).get('result') or {}
            if found:
                _, note = await wf.read_note(found['id'])
                try:
                    prior_result = _retain_precision(
                        parse_note(note, replacing=set(PARTS) - {'result'}), previous,
                        found.get('modifiedAt', found.get('modified')))['result'] or {}
                except ValueError:
                    pass  # A supplied Result can still repair its damaged old stamp.
                if (progress is not None and purpose is None and result is None and owed is None
                        and report_add is None and seal_request is None):
                    try:
                        live = parse_note(note)
                    except ValueError:
                        live = None  # The ordinary path repairs Progress or names the damaged part.
                    if live and (live.get('progress') or {}).get('text') == _progress_text(progress, lambda _: None):
                        live = _retain_precision(live, previous, found.get('modifiedAt', found.get('modified')), children=children)
                        if previous and all(previous.get(k) == v for k, v in _public_parts(live).items()):
                            return display_card(previous)
                        return self._save(self._project(identity, found, live, previous, 'sync', kind,
                                                        room=getattr(wf, '_state_room', None)))
                replacing = {key for key, value in (('purpose', purpose), ('progress', progress),
                                                   ('result', result), ('reports', report_add), ('owed', owed),
                                                   ('seal_request', seal_request))
                             if value is not None}
                parts = _retain_precision(parse_note(note, replacing=replacing), previous,
                                          found.get('modifiedAt', found.get('modified')), children=children)
                # Purpose still needs its prior revision number when replaced.
                # A malformed Purpose stamp is repairable from its last local
                # revision, without inventing a second Purpose or a new gate.
                if purpose is not None:
                    try:
                        parts['purpose'] = parse_note(note, replacing=set(PARTS) - {'purpose'})['purpose']
                    except ValueError:
                        parts['purpose'] = (previous or {}).get('purpose')
                # A report joins the lines already there; a malformed Reports stamp is
                # repaired from the last local card, as Purpose's is.
                if report_add is not None:
                    try:
                        parts['reports'] = parse_note(note, replacing=set(PARTS) - {'reports'})['reports']
                    except ValueError:
                        parts['reports'] = (previous or {}).get('reports')
                    parts = _retain_precision(parts, previous, found.get('modifiedAt', found.get('modified')), children=children)
            _, seen = _state(identity, room=getattr(wf, '_state_room', None))
            try:
                updated = replace_parts(parts, by=by, at=self.clock(), purpose=purpose, progress=progress,
                                        result=result, owed=owed, state=state, state_seen=seen, why=why,
                                        warn=lambda _: None,  # advice was already emitted once above
                                        report_add=report_add, report=report, no_report=no_report,
                                        seal_request=seal_request)
            except ValueError as error:  # the done rule's refusal names this program's root
                raise ValueError(str(error).replace('[ap:‹ROOT›]', f'[ap:{core}]')) from None
            if problem:
                self.warn(f'{identity.get("name") or root}: {problem}; the card is still written, but this root '
                          f'cannot be sealed. Check it with oc.sh records_check "[ap:{core}]".')
            note = render_note(updated)
            if found:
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
            if children and children[0]['id'] != found['id']:
                await _call(wf, 'node', 'move', {'node_handle': found['id'],
                            'parent_handle': identity['id'], 'position': 'top'})
            # Export only the card (normally a leaf), for same-snapshot exact
            # note+modifiedAt. This never exports the program's records/history.
            reply = await _call(wf, 'node', 'export', {'node_handle': found['id']})
            record = next((n for n in reply.get('nodes', []) if n['id'] == found['id']), None)
            if record is None:
                raise RuntimeError('written card snapshot unavailable; sync will heal it')
            if record.get('note', '') != note:
                # A later hand edit can win after our acknowledgement; project it,
                # not the older text we wrote. No confirmation/gate on showing it.
                updated = _retain_precision(parse_note(record.get('note') or ''), previous,
                                            record.get('modifiedAt', record.get('modified')), children=children)
            card = self._save(self._project(identity, record, updated, previous, 'write', kind,
                                            room=getattr(wf, '_state_room', None)))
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
    #   comment=Verify a bound Conductor's Room hold before local healing; then retain part precision under the program flock, publishing the rebuildable cache with no local-only section (prog_records owns them and load merges them back). Never replace newer card data with older data or persist derived Progress.,
    # ]
    async def sync(self, wf, root, *, source='sync'):
        """No Workflowy writes. source='fresh' for a single-card popup read.

        The pane/CLI owns the read's observer deadline/fail-soft presentation.
        This module does not hide the last local card on a failed fresh read;
        an unreadable previous file fails the mutation rather than replacing it.
        Return the shared display view, retaining raw part clocks and optional
        report creation metadata from the same snapshot or prior local item.
        """
        if source not in ('sync', 'fresh'):
            raise ValueError('sync source must be sync or fresh')
        core = await _root_core(wf, root)
        self._require_hold(core)
        async with self._async_locked(core):
            identity, children = await _terrain(wf, f'[ap:{core}]')
            previous = self.load(core, strict=True)
            found = find_card(children, warn=self.warn)
            if found is None:
                return display_card(previous)
            modified = found.get('modifiedAt', found.get('modified'))
            old_modified = (previous or {}).get('workflowy_modified')
            if previous and old_modified is not None and (modified is None or modified < old_modified):
                return display_card(previous)
            parts = _retain_precision(parse_note(found.get('note') or ''), previous, modified, children=children)
            return self._save(self._project(identity, found, parts, previous, source,
                                            room=getattr(wf, '_state_room', None)))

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
    #   id=program-cards@ProgramCards.scheduled_wait,
    #   slice_labels=opc-basic,opc-pane,opc-desk-delivery,
    #   kind=ast,
    #   comment=Schedule or clear one typed scheduled-event wait under the program flock, with the card's JSON commit FIRST and the Mail wake SECOND: require_live is read before any mutation, --until appends a w-… wait with id/wait_id/due_at/reason/wake_key and enqueues its prog-wait wake, --clear ends every active scheduled wait and withdraws each pending wait wake; the flock is held across JSON and SQLite.,
    # ]
    def scheduled_wait(self, root, *, until=None, why=None, clear=False, by=None):
        """Local-only, cutover-gated (P4): add or clear this program's scheduled-event waits.

        ``--until`` (epoch seconds): append one typed wait and enqueue its ``prog-wait:‹program›:‹wait_id›`` wake.
        ``--clear``: end every active scheduled wait and withdraw its pending wake. The program flock is taken first,
        the card's JSON is the authoritative commit before any Mail row is written, and a pre-cutover mailbox fails
        closed (``MailNotLive``) with zero JSON mutation. → the card record after the change."""
        core = core_of(root)
        prog = f'[ap:{core}]'
        self._require_hold(core)
        from engine.msg import Mail
        from engine.seats import Seats
        from engine.store import Store
        with self._locked(core):
            card = self.load(core, strict=True)
            if card is None:
                raise ValueError(f'{root}: no card record, so no scheduled wait is written')
            now = float(self.clock())
            waits = list(card.get('waits') or [])
            with Store.open() as store:
                Mail.ensure(store)
                mail = Mail(store, Seats(store))
                mail.require_live()
                if clear:
                    cleared = []
                    for item in waits:
                        if (isinstance(item, dict) and item.get('wait_kind') == 'scheduled_event'
                                and item.get('ended') is None):
                            item['ended'] = {'why': 'cleared', 'at': now}
                            cleared.append(str(item.get('wait_id') or item.get('id')))
                    if cleared:
                        card['waits'] = waits
                        card['written_at'] = now
                        self._save(card)                      # authoritative JSON first
                        for wait_id in cleared:
                            pending = store.read("SELECT id FROM msg_messages WHERE kind='wake' "
                                                 "AND state='pending' AND program=? AND about=?",
                                                 (prog, f'wait:{wait_id}'))
                            for row in pending:
                                mail.withdraw(row['id'], by='engine', why='wait_cleared')
                    return display_card(card)
                if until is None:
                    raise ValueError('a scheduled wait needs --until or --clear')
                wait_id = f'w-{int(until)}-{secrets.token_hex(4)}'
                wake_key = f'prog-wait:{prog}:{wait_id}'
                waits.append({'id': wait_id, 'wait_id': wait_id, 'wait_kind': 'scheduled_event', 'source': 'typed',
                              'since': now, 'due_at': float(until), 'reason': why, 'ref': None,
                              'wake_key': wake_key, 'ended': None})
                card['waits'] = waits
                card['written_at'] = now
                self._save(card)                              # authoritative JSON first
                mail.send(key=wake_key, kind='wake', when='now', not_before=float(until), sender='engine',
                          recipient=f'program:{prog}', program=prog, about=f'wait:{wait_id}', body=why or '',
                          authority='system', sender_actor='engine', sender_class='system',
                          author_kind='system_notice', wake_landed=False)
                return display_card(card)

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
