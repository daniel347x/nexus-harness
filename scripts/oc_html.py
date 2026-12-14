#!/usr/bin/env python3
"""oc.sh html: the one door of an HTML report. A report is one Anchor Point with one folder and one address.

    oc.sh html open --about "[ap:X]" --name-file N --trigger stop|wave|discretion|request|desk
                    [--brief-file ‹file | -›] [--human "[ap:‹For the human page›]" …] [--also "[ap:‹program›]" …]
                    [--under "[ap:‹page›]"] [--reuse "[ap:‹a report to take up again›]"]
    oc.sh html land "[ap:‹ID›]" [--name-file N] [--human "[ap:…]" …] [--also "[ap:…]" …]

N holds the name (60 characters at most). Short uncomplicated names may still use --name TEXT.
Words never go inside a command's quotes: long prose or $, backticks and quotes go by file or quoted heredoc.

open finds the home (the program X sits in: live, sealed, archived or none), mints the report page (🖼️ HTML report ·
‹name›, #prog-html; its own AP-ID is the report's identifier) under the home's root or --under, writes its head, the
brief and the writer's briefing into it, makes its folder in nexus-data (Exporter.folder_for), puts its line on the
card as being written, and prints the writer's start command and the land command. --reuse takes an existing report
up again (a dead writer's, or one to update) and mints nothing. The brief is what only the taker holds: at a stop or
a wave's end it may be left out, and one standing line takes its place; at discretion, on request and for desk it is
required.
Between the head and the brief, open lists Dan's recorded words (his follow-ups, rulings and steers) since the
program's last report landed, dated, with handles, the writer's first read (gather_words; leg 6, DECISION [ap:F7LAUA]).

land reads the report's committed row, checks index.html, copies its marked lead to lead.json (missing or empty: warn;
desk: refuse), commits the folder (Exporter.commit_artifact, under the export's lock), then commits the report's
landing — artifact path and digest, writer provenance and links — in the engine, and only then renders the page, the
card(s) and each For-the-human page that can still be written (looked at first, never tried) one way from that
committed state; it checks the address answers, and prints the report's line first. Run again, it repeats nothing
already done. The page, its head and its links are projections: no report state is ever parsed back out of them.

The report's row, briefs and links live in prog_reports / prog_report_briefs / prog_report_links (engine prog.reports);
the door commits them first and renders Workflowy from them one way. An engine whose cards are not migrated refuses
before any page, folder or mirror.

Spec: [ap:7KCEA8] rev 2, page B §1 and §6, as amended by rev 2.1 [ap:ZE2IP8] §3; the contract is page D §1, locked
by DECISION [ap:OHVTJN] and amended by DECISION [ap:QXASD1].
Exit 0 done (warnings included) · 1 refused, a failed check or an incomplete publication · 2 bad use · 75 the engine's
cards are not migrated (nothing written). Committed artifact and metadata outcomes survive a later projection failure.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.request

import oc_export
import oc_export_layout as L
import phone_links_server
import program_cards
from program_cards import ProgramCards
from published_source import stable_entry

HERE = Path(__file__).resolve().parent
NAME_CHARS = 60
TRIGGERS = ('stop', 'wave', 'discretion', 'request', 'desk')
TAG = 'prog-html'
TITLE = '🖼️ HTML report · '
WRITER_AGENT = 'quick-opus55-xhigh'   # CAST default; seat quick resolves RESEARCH.explain through the program overlay
FIRST = '**HTML report** · '
AP = re.compile(r'\[ap:([A-Za-z0-9]{6})\]')
# The door's report read pages through Room.reports: a full page means more exist, so it grows until a short page —
# never a fixed report-count ceiling, and the narrow Room default stays as it is.
REPORT_PAGE = 100
BRIEFING = '## How this page is written and landed'
FOR_AGENT = ('For an agent: read the file itself; its source carries every diagram. `oc.sh export dir "[ap:{id}]"` '
             'prints its folder, and `curl -s {address}` gives the same source. Never a summarizing fetch.')
# The brief of a program's own report (a stop, a wave's end) when its taker wrote none (rev 2.1 §3.2).
NO_BRIEF = ("None was written. This is the program's own report (trigger: {trigger}): nobody asked for it by name. "
            'HTML REPORT [ap:JMH50D] section 1 says what it covers, and section 2 how its writer finds what matters.')
# The list of Dan's recorded words between the head and the brief (gather_words), and the two capture forms it reads
# besides his recorded steers: ⚡ QUICK PROGRAM's `↪ Follow-up · …` and its `Ruling` child of the job.
WORDS = "## Dan's words since the last report"
WORDS_CUT = 100                                   # characters of one message's words in the list
FOLLOW_UP = re.compile(r'^↪️?\s*Follow-up\b\s*(?:·\s*)?')
RULING = re.compile(r'^\W*Ruling\b\s*(?:·\s*)?')


class Refused(Exception):
    """A refused input or incomplete publication (exit 1); any already committed outcomes are retained."""


# ----------------------------------------------------------------------------- small pieces

async def _call(wf, family, verb, params):
    answer = await wf.call(family, verb, params)
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except ValueError:
            raise RuntimeError(f'{family}.{verb}: {answer[:300]}') from None
    if not isinstance(answer, dict) or answer.get('error') or answer.get('success') is False:
        raise RuntimeError(f'{family}.{verb} failed: {str(answer)[:300]}')
    return answer


def _stamp(at: float) -> str:
    return f'{L.eastern(at):%Y-%m-%d %H:%M}'


async def _read(wf, handle: str) -> tuple[str, str]:
    """A live page without the client's fixed name frame or note-framing newlines; neither carries report state."""
    name, note = await wf.read_note(handle)
    return (name or '').removeprefix('[name: not editable] '), (note or '').strip('\n')


def _ap(handle: str) -> str:
    """[ap:CORE] for an AP-shaped handle; any other handle as given."""
    match = AP.fullmatch(handle.strip()) or re.fullmatch(r'([A-Za-z0-9]{6})', handle.strip())
    return f'[ap:{match[1].upper()}]' if match else handle.strip()


def _caller() -> str:
    """The session running the door, as oc_card.default_writer finds a card's writer."""
    from oc_launch import launched_by
    return os.environ.get('OC_CARD_BY') or launched_by() or 'a session not recorded'


def _exporter(wf=None, clock=time.time) -> oc_export.Exporter:
    """The export, on the door's own clock: a page in no program gets its reports/‹yyyy›/‹mm›/ folder from the same
    clock that stamps its head. Daemon scratch uses the export's Windows-visible selector, not the artifact repository."""
    settings = oc_export.load_settings()
    repo = oc_export.open_repo(settings, create=False)
    source = oc_export.Source(wf, oc_export.render_scratch_dir(repo)) if wf is not None else None
    return oc_export.Exporter(repo, source, settings, journal=None, clock=clock, log=lambda *a: None)


# ----------------------------------------------------------------------------- the report's committed state

def _require_migrated() -> None:
    """The cards cutover gate: an unmigrated engine refuses here, before any page, folder or mirror (exit 75)."""
    from engine.prog.cards import CardsStore
    from engine.store import Store
    store = Store.open()
    try:
        CardsStore.require_migrated(store)
    finally:
        store.close()


@contextmanager
def _writable_store():
    """The engine store the door commits through, checked migrated before anything is done with it."""
    from engine.prog.cards import CardsStore
    from engine.store import Store
    store = Store.open()
    try:
        CardsStore.require_migrated(store)
        yield store
    finally:
        store.close()


@contextmanager
def _reader_room():
    """The door's authoritative reads: Room over Store.reader(), closed here even when the read fails."""
    from engine.room import Room
    from engine.store import Store
    store = Store.reader()
    try:
        yield Room.over(store)
    finally:
        store.close()


def _room_error(answer: dict) -> Exception:
    """The exception one failed Room answer stands for: migration pending is the 75 gate, anything else a refusal."""
    error = answer.get('error') or {}
    code = error.get('code')
    if code in ('cards_migration_pending', 'prog_migration_pending'):
        from engine.store import ProgNotMigrated
        return ProgNotMigrated(error.get('message') or code)
    return RuntimeError(f"{error.get('message') or 'the engine answered no report facts'} ({code or 'failed'})")


def _typed_report(ident: str) -> dict | None:
    """One report's committed row, links and brief history, read through Room on Store.reader(); None when absent."""
    with _reader_room() as room:
        answer = room.report(ident)
    if answer.get('ok'):
        return answer.get('data')
    if (answer.get('error') or {}).get('code') == 'not_found':
        return None
    raise _room_error(answer)


def _typed_reports(core: str) -> list[dict]:
    """Every report of one program — its own home or also on it — with its committed links and brief history: all of
    them, as the door's old whole-tree walk saw, through Room on Store.reader(). A full page means more exist, so the
    read grows its own page until one comes back short; there is no fixed report-count ceiling."""
    limit = REPORT_PAGE
    while True:
        with _reader_room() as room:
            answer = room.reports(home_program=f'[ap:{core}]', include_also=True, include_briefs=True, limit=limit)
        if not answer.get('ok'):
            raise _room_error(answer)
        items = answer.get('items')
        if items is None:
            items = (answer.get('data') or {}).get('items')
        items = list(items or [])
        if len(items) < limit:
            return items
        limit *= 2


def _links(report: dict | None, kind: str) -> list[str]:
    """The committed links of one report, one kind, in their stored order."""
    return [link['target_ap'] for link in (report or {}).get('links') or [] if link.get('link_kind') == kind]


def _latest_brief(briefs: list[dict]) -> dict | None:
    return briefs[-1] if briefs else None


def _report_head(report: dict, *, brief: dict | None, human: list[str], also: list[str], address: str) -> dict:
    """The render-side head of one report: its state, provenance and links, all from its committed row and briefs."""
    writing = report.get('state') in ('open', 'writing')
    last = brief or {}
    since_at = last.get('opened_at') if writing else None
    return {
        'about': report.get('about_ref'), 'home': report.get('home_program'), 'human': list(human),
        'also': list(also), 'address': address,
        'landed': _stamp(report['landed_at']) if report.get('landed_at') is not None else None,
        'writer': report.get('landed_by'),
        'updated': _stamp(report['updated_at']) if report.get('updated_at') is not None else None,
        'since': _stamp(since_at if since_at is not None else report['created_at']) if writing else None,
        'opened_by': last.get('opened_by') if writing else None,
        'trigger': report.get('trigger_kind'),
        'taker': last.get('opened_by'),
    }


def _brief_blocks(briefs: list[dict]) -> str:
    """Every brief in its recorded order: the first bare, each later one with its stamp and its opener."""
    blocks = []
    for seq, brief in enumerate(briefs, 1):
        heading = '## Brief'
        if seq > 1:
            heading += f" · {_stamp(brief['opened_at'])}"
            if brief.get('opened_by'):
                heading += f" · opened by {brief['opened_by']}"
        blocks.append(f"{heading}\n\n{brief.get('brief_text') or ''}".rstrip())
    return '\n\n'.join(blocks)


def _last_landing(reports: list[dict]) -> tuple[str, str] | None:
    """(its Eastern stamp, its AP) of the newest landing, as the report heads used to give it."""
    landed = [(_stamp(item['updated_at'] if item.get('updated_at') is not None else item['landed_at']),
               item['report_ap']) for item in reports if item.get('landed_at') is not None]
    return max(landed) if landed else None


def _last_landing_epoch(reports: list[dict]) -> float | None:
    """The newest landing, in epoch seconds: the instant Dan's words are gathered from."""
    stamps = [float(item['updated_at'] if item.get('updated_at') is not None else item['landed_at'])
              for item in reports if item.get('landed_at') is not None]
    return max(stamps) if stamps else None


def _writer_result(rest: str, line: str) -> str | None:
    """The body of the page's newest literal Result heading (the writer's own provenance); None when it has none.
    The door's own one-line landing Result is not the writer's, so it never becomes writer provenance."""
    from oc_landing import read_landing
    landing = read_landing(rest)
    if landing.state != 'result' or landing.line is None:
        return None
    body = '\n'.join(rest.split('\n')[landing.line + 1:])
    stopped = re.split(r'(?m)^## ', body, 1)[0].strip()
    return None if not stopped or stopped == line else stopped


def probe(ident: str) -> bool:
    """Does the address answer? Asked of the phone-links server itself."""
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{phone_links_server.PORT}/r/{ident}/', timeout=5) as reply:
            return reply.status == 200
    except OSError:
        return False


def _archived(reply: dict, rows: list[dict]) -> bool:
    return bool(reply.get('archived') or reply.get('archive_warning') or any(r.get('archived') for r in rows))


async def chain(wf, handle: str) -> tuple[list[dict], bool]:
    """One node.ancestors read: the rows from the Workflowy root to the handle, and whether an archive answered."""
    reply = await _call(wf, 'node', 'ancestors', {'node_handle': handle, 'detail': 'full', 'metrics': False,
                                                  'markers': False})
    rows = [r for r in reply.get('rows') or [] if r.get('id')]
    if not rows:
        raise Refused(f'{handle}: not found')
    return rows, _archived(reply, rows)


async def writable(wf, handle: str) -> str | None:
    """Look, never try (a refused write marks a frozen page contested): None, or why the page takes no write."""
    rows, archived = await chain(wf, handle)
    if archived:
        return 'archived'
    frozen = next((r for r in reversed(rows) if L.is_frozen(r.get('name'))), None)
    if frozen is None:
        return None
    return 'frozen' if frozen is rows[-1] else f'inside a frozen page ({frozen.get("ap_id") or frozen["id"][:8]})'


async def find_home(wf, handle: str) -> dict:
    """The program a handle sits in (the handle itself when it is a root): live, sealed, archived or none. Only a live
    home takes a write beneath its root; its direct children come with it (one scry, as ProgramCards reads them)."""
    rows, archived = await chain(wf, handle)
    target = rows[-1]
    root = next((r for r in reversed(rows) if L.is_program_root(r.get('name'))), None)
    home = {'target': target, 'subject': target.get('ap_id') or target['id'], 'root': root, 'core': None,
            'state': 'none', 'why': 'it sits in no program', 'children': [], 'git_none': False}
    if root is None:
        return home
    core = L.ap_of(root.get('name')) or root['id'][:8]
    home.update(core=core, git_none=L.has_tag(root.get('name'), L.OPT_OUT_TAG))
    if archived:
        return {**home, 'state': 'archived', 'why': f'its program [ap:{core}] is archived'}
    import oc_seal_status
    identity, children = await program_cards._terrain(wf, root['id'])
    sealed, why = await oc_seal_status.sealed_now(core, identity.get('note') or '', wf.read_note)
    if sealed == 'sealed':
        return {**home, 'state': 'sealed', 'why': f'its program [ap:{core}] is sealed ({why})'}
    return {**home, 'state': 'live', 'why': None, 'children': children}


# ----------------------------------------------------------------------------- the report page's note

def first_line(head: dict) -> str:
    """The head's first line: being written, landed, updated, taken up again (D §1.1)."""
    if not head.get('landed'):
        return (f"{FIRST}being written since {head['since']} · opened by "
                f"{head['opened_by'] or 'a session not recorded'} · trigger: {head['trigger']}")
    line = f"{FIRST}landed {head['landed']} · written by {head['writer']} · trigger: {head['trigger']}"
    line += f" · updated {head['updated']}" if head.get('updated') else ''
    return line + (f" · being written since {head['since']}" if head.get('since') else '')


def head_block(head: dict, *, ident: str, file_line: str) -> str:
    lines = [first_line(head)] + ([f"About → {head['about']}"] if head.get('about') else [])
    lines += [f"Home → {head['home']}"] if head.get('home') else []
    lines += [f'For the human → {page}' for page in head['human']]
    lines += [f'Also on → {page}' for page in head['also']]
    lines += [f"Address → {head['address']}", f'File → {file_line}',
              FOR_AGENT.format(id=ident, address=head['address'])]
    return '\n'.join(lines)


def briefing(ident: str, home_core: str | None) -> str:
    """The writer's fixed briefing (D §1.1, as rev 2.1 §3.1 and leg 6 amend it), the same every time: with it the note
    is a fresh writer's whole prompt. The Dan's-words bullet (leg 6's three sentences: his words first and the SkyView
    by name, the dating rule, say which it followed) and the dig-in bullet need the home program, so a page in no
    program has neither."""
    dans = ("- Begin with Dan's words: read every message in the list above, by its handle, and open the program's "
            'SkyView by name (the page tagged #prog-skyview--expand, or the SkyView line of its job or Brief). Words an '
            "earlier report's brief already quotes belonged to that report; words given since the last report landed "
            'are for this one; older words count only if they say "from now on". Under the page\'s title, say which of '
            'his words it followed, by handle, or that none applied.\n'
            if home_core else '')
    dig = (f'- Dig in before you write; it may take time. One free look first: oc.sh engage "[ap:{home_core}]". Then '
           f'the standing account, in the background: oc.sh view "[ap:{home_core}]" -v --no-modal --wait 3000. Then '
           'your questions to the boom, one for each thing the page turns on, side by side in the background: '
           f'oc.sh view "[ap:{home_core}]" -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:{ident}]". And '
           "oc.sh ask to the program's Conductor or to the worker who did a piece (--max 540 --when-idle 300). Then "
           'the records they point to.\n'
           if home_core else '')
    return (f'{BRIEFING}\n\n'
            'You are the writer of this report: a quick worker started on this page, or the taker itself. Either way:\n'
            f'- Write the page as index.html in the folder `oc.sh export dir "[ap:{ident}]"` prints: one self-contained '
            'file, pictures inline. Commit nothing yourself.\n'
            f'- Its head shows its name and [ap:{ident}], as text Dan can copy.\n'
            f'{dans}'
            '- Read HTML REPORT [ap:JMH50D] first: its section 1 says what this page covers when nobody asked for it by '
            "name, and its section 2 how you dig in before you write. Words of Dan's in the brief above outrank both.\n"
            f'{dig}'
            f'- When it is written: oc.sh html land "[ap:{ident}]". Its first printed line opens your Result, which you '
            'write below as ## Result: what you read, whom you asked, what you checked yourself, what you inferred.')


def _split(note: str) -> tuple[str, str]:
    """(head block, the rest) of a report page's note."""
    head, sep, rest = note.partition('\n\n')
    return head, rest


def report_line(name: str, ident: str, address: str) -> str:
    return f'HTML report → {name} · [ap:{ident}] · {address}'


def page_name(name: str) -> str:
    return TITLE + name


def _file_line(repository: Path, folder: Path, ident: str) -> str:
    rel = folder.resolve().relative_to(repository.resolve()).as_posix()
    if rel.startswith(('programs/', 'docks/')):
        return f"artifacts/{ident}/index.html, in the home's nexus-data folder"
    return f'{rel}/index.html, in nexus-data'


# ----------------------------------------------------------------------------- Dan's words since the last report

def _excerpt(text: str, cut: int = WORDS_CUT) -> str:
    """One line of at most `cut` characters, cut at a word."""
    line = ' '.join((text or '').split())
    return line if len(line) <= cut else line[:cut - 1].rsplit(' ', 1)[0].rstrip(' ,;:·') + '…'


def _steer_words(note: str) -> str | None:
    """The message a recorded steer carries: what follows its `*Sent by oc_steer.py …*` line (record_steer's form);
    None for any other note (a 💬 Q&A is the asker's, unlabelled)."""
    lines = (note or '').split('\n')
    at = next((i for i, line in enumerate(lines) if line.startswith('*Sent by ')), None)
    return '\n'.join(lines[at + 1:]).strip() if at is not None else None


def _drop_words(rest: str) -> str:
    """A report page's note after its head, without the door's list of Dan's words (open writes it afresh)."""
    if not rest.startswith(WORDS):
        return rest
    cut = re.search(r'^## ', rest[len(WORDS):], re.M)
    return rest[len(WORDS) + cut.start():] if cut else ''


# @beacon[
#   id=oc-html@gather_words,
#   slice_labels=opc-html-report,opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=The report page's list of Dan's words (D §1.1 as leg 6 amends it), which open writes between the head and the brief: one whole-tree scry of the home program (a nested program and completed nodes left out) finds his ↪ Follow-up and Ruling nodes and the recorded steers whose label is his (oc_steer.dans_words), dated by createdAt. The program's reports, their landing times and brief texts come committed from Room.reports on Store.reader; a page is a report only when its AP is in that typed set. Since the last landing, newest first, each marked when another report's brief quotes its handle or it sits under another report's page; older ones on one Earlier line. Never stops an open: a tree it cannot read is said in the section, and migration pending is never turned into absence.,
# ]
async def gather_words(wf, home: dict, ident: str) -> str:
    """The section `## Dan's words since the last report` for report `ident` ('' when the page has no home program).
    Never raises except migration pending: what could not be read is said in the section, and the open goes on."""
    if not home.get('core') or not home.get('root'):
        return ''
    try:
        lines = await _gather(wf, home, ident)
    except Exception as error:  # noqa: BLE001 — the gather never stops an open
        from engine.store import ProgNotMigrated
        if isinstance(error, ProgNotMigrated):
            raise
        lines = [f'Not gathered ({str(error)[:160]}): find his follow-ups, rulings and recorded steers yourself '
                 '(HTML REPORT [ap:JMH50D] section 2, item 3).']
    return '\n'.join([WORDS, '', *lines])


async def _gather(wf, home: dict, ident: str) -> list[str]:
    import oc_steer
    core = home['core']
    reports = _typed_reports(core)                # committed report rows, links and briefs: the only report state
    report_aps = {item['report_ap']: item for item in reports}
    answer = await _call(wf, 'node', 'scry', {'root_handle': home['root']['id'], 'size_limit': 2 ** 63 - 1,
                                              'allow_anchor_dock': True})
    if answer.get('export_root_children_status', 'complete') != 'complete':
        raise RuntimeError("the program's tree came back incomplete")
    words = []                                    # his messages; a report's subtree is "sent to" its writer

    def walk(nodes, under):
        for node in nodes:
            name = node.get('name') or ''
            if node.get('completed') or L.is_program_root(name):
                continue                          # done with; or another program's
            note, own = node.get('note') or '', L.ap_of(name)
            if own and f'[ap:{own}]' in report_aps:   # a report page this program committed
                walk(node.get('children') or [], own)
                continue
            title, kind, text = L.plain_title(name), None, ''
            if FOLLOW_UP.match(title):
                kind, text = 'follow-up', FOLLOW_UP.sub('', title, count=1)
            elif RULING.match(title):
                kind, text = 'ruling', RULING.sub('', title, count=1)
            elif L.has_tag(name, oc_steer.STEER_TAG):
                message = _steer_words(note)
                if message and oc_steer.dans_words(message):
                    label = oc_steer.LABEL_HEAD.match(message)
                    body = message[label.end():].split('\n\n', 1)[0]
                    tail = oc_steer.LABEL_TAIL.search(body)
                    kind, text = f"steer, Dan {label.group('dan')}", body[:tail.start()] if tail else body
            if kind:
                words.append({'at': float(node.get('createdAt') or 0), 'handle': f'[ap:{own}]' if own
                              else node['id'][:8], 'kind': kind, 'text': _excerpt(text), 'under': under})
            walk(node.get('children') or [], under)

    walk(answer.get('children') or [], None)
    last = _last_landing(reports)                 # (its time, its ID): the newest landing, a --reuse's own included
    briefs = {item['report_ap']: '\n'.join(brief.get('brief_text') or '' for brief in item.get('briefs') or [])
              for item in reports if item['report_ap'] != f'[ap:{ident}]'}
    words.sort(key=lambda w: w['at'], reverse=True)
    since, earlier = [], []
    for w in words:                               # to the minute, as the heads give a landing
        (since if last is None or _stamp(w['at']) >= last[0] else earlier).append(w)

    def line(w):
        took = [r for r, text in briefs.items() if w['handle'] in text]
        marks = [f"quoted in the brief of {', '.join(took)}"] if took else []
        if w['under'] and w['under'] != ident:
            marks.append(f"sent to the writer of [ap:{w['under']}]")
        return ' · '.join([f"- {_stamp(w['at'])}", w['handle'], w['kind'], *([w['text']] if w['text'] else []),
                           *marks])

    if last is None:
        first = ('No report of this program has landed yet: all of his recorded follow-ups, rulings and steers in '
                 'this program, newest first.' if words else 'None on record in this program.')
    elif since:
        first = (f'Since {last[1]} landed ({last[0]}), newest first: his recorded follow-ups, rulings and '
                 'steers in this program.')
    else:
        first = f'None since {last[1]} landed ({last[0]}).'
    lines = [first, *(line(w) for w in since)]
    if earlier:
        lines += ['', 'Earlier, before it landed: ' + ' · '.join(f"{_stamp(w['at'])} {w['handle']}" for w in earlier)]
    return lines


# ----------------------------------------------------------------------------- the card lines

# @beacon[
#   id=oc-html@_card_lines,
#   slice_labels=opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=The report-to-card seam: carry the report's committed created_at through the existing card item; nothing is inferred from the page, the open/reuse or the publication clock. Update live cards only and skip identical retained items on a repeated landing.,
# ]
async def _card_lines(wf, programs: list[tuple[str, str]], item: dict, *, skip_if_first=False) -> list[str]:
    """Put one report on its live cards with the creation time its committed row holds.

    Creation is typed metadata (prog_reports.created_at); nothing is inferred from
    the page, the open/reuse or the publication clock. The legacy skip_if_first
    flag skips an identical retained item anywhere in the creation-sorted list,
    so re-landing an older report stays a no-op.
    """
    out, cards = [], ProgramCards()
    for core, state in programs:
        if state != 'live':
            out.append(f'⚠️ no card line: [ap:{core}] is {state}')
            continue
        if skip_if_first:
            shown = (cards.load(core) or {}).get('reports') or {}
            if any(all(i.get(key) == value for key, value in item.items()) for i in shown.get('items') or []):
                out.append(f'card     [ap:{core}] already lists it')
                continue
        try:
            await cards.write(wf, f'[ap:{core}]', by='oc.sh html', report_add=item)
            out.append(f'card     [ap:{core}] · {program_cards.report_line(item)}')
        except Exception as error:  # noqa: BLE001 — once the page exists, a card is a warning
            out.append(f'⚠️ no card line: [ap:{core}]: {error}')
    return out


async def _programs(wf, home: dict, also: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """The home (if any) and each --also program, as (core, state); --also handles resolved to their program roots."""
    programs = [(home['core'], home['state'])] if home.get('core') else []
    resolved = []
    for handle in also:
        other = await find_home(wf, handle)
        if other['core'] is None:
            raise Refused(f'--also {handle}: {other["why"]}')
        resolved.append(f"[ap:{other['core']}]")
        if all(core != other['core'] for core, _ in programs):
            programs.append((other['core'], other['state']))
    return programs, resolved


# ----------------------------------------------------------------------------- open

# @beacon[
#   id=oc-html@open_report,
#   slice_labels=opc-html-report,opc-basic,opc-addressing,opc-cards-reports,
#   kind=ast,
#   comment=Open (or take up again) one HTML report: discover home via find_home (node.ancestors #prog-root/#git--none + depth-1 scry + sealed_now) and check --reuse writability (node.ancestors #frozen) while reading the live note to preserve its post-briefing tail; mint identity, commit prog_reports/brief/links through ReportsStore first, then gather_words (whole-tree scry), resolve folder via Exporter.folder_for (ancestors walk), render the page and cards, and emit the start receipt; unmigrated engine refuses 75.,
# ]
async def open_report(wf, *, about: str, name: str, trigger: str, brief: str, human=(), also=(), under=None,
                      reuse=None, by=None, clock=time.time, receipt_out: dict | None = None) -> list[str]:
    """Open a human-kind report (or take it up again) and return the printed lines.

    Validation refusals and CardsNotMigrated (exit 75) precede identity allocation.
    The row, brief and links commit before page and card projection; a later projection failure retains those facts."""
    name = ' '.join((name or '').split())
    if not name or len(name) > NAME_CHARS:
        raise Refused(f'--name is one line of 1 to {NAME_CHARS} characters ({len(name)} given)')
    if trigger not in TRIGGERS:
        raise Refused(f'--trigger is one of {", ".join(TRIGGERS)}')
    if not (brief or '').strip() and trigger not in ('stop', 'wave'):
        raise Refused('the brief is empty: a report at your discretion names its DECISION, and one on request carries '
                      'his words; a Desk report carries its card')
    from engine.prog.reports import ReportsStore
    _require_migrated()
    home = await find_home(wf, about)
    if home['state'] != 'live' and not under:
        raise Refused(f'no report page can sit under its home: {home["why"]}. Add --under "[ap:‹a page that takes a '
                      'write›]" (your own result page, say); its file still goes to the right folder.')
    reuse_id = _ap(reuse) if reuse else None
    typed, prior, tail = None, [], ''
    if reuse:
        if not AP.fullmatch(reuse_id):
            raise Refused('--reuse takes the report\'s [ap:ID]')
        ident = AP.fullmatch(reuse_id)[1].upper()
        typed = _typed_report(f'[ap:{ident}]')
        if typed is None:
            raise Refused(f'--reuse [ap:{ident}] is not a report the door opened: the engine holds no report row for '
                          'it, and its page is never read as authority')
        why = await writable(wf, f'[ap:{ident}]')
        if why:
            raise Refused(f'--reuse [ap:{ident}] is {why}: it takes no write')
        _, note = await _read(wf, f'[ap:{ident}]')
        prior = typed.get('briefs') or []
        tail = _body(_drop_words(_split(note)[1]))[1].strip()
    humans = _merge(_links(typed, 'human_page'), [_ap(page) for page in human])
    programs, also_pages = await _programs(wf, home, _merge(_links(typed, 'also_program'), [_ap(a) for a in also]))
    exporter = _exporter(wf, clock)              # the export set up, and the address composable: before any write
    phone_links_server.address('AAAAAA')
    by = by or _caller()
    now = clock()
    lines = []
    program_reports = _typed_reports(home['core']) if home.get('core') else []
    for item in program_reports:                 # this program's reports still being written (a typed read)
        if item.get('state') not in ('open', 'writing') or item['report_ap'] == reuse_id:
            continue
        brief_at = (_latest_brief(item.get('briefs') or []) or {}).get('opened_at') or item['created_at']
        lines.append(f"⚠️ already open: {item['report_ap']} · {item['title']} · being written since "
                     f"{_stamp(brief_at)}")
    last_landing = _last_landing_epoch(program_reports)
    parent = under or (home['root'] or {}).get('id')
    words = (brief or '').strip() or NO_BRIEF.format(trigger=trigger)
    title = typed['title'] if typed else name
    page_title = None
    if not typed:                                # identity before the row: the AP is minted, nothing semantic rendered
        try:
            reply = await _call(wf, 'anchor', 'point.capture', {
                'parent_handle': parent, 'name': TITLE.rstrip(' ·'), 'tags': [TAG], 'ap_id': 'auto',
                'record_kind': 'human', 'content': FIRST.strip()})
        except Exception as error:  # noqa: BLE001 — never retried blindly: read back first
            raise Refused(f'the report page capture under {parent} failed or its outcome is unknown ({error}): read '
                          'that page\'s children before running open again; a page already made is taken up with '
                          '--reuse "[ap:‹its ID›]"') from None
        minted = reply.get('ap_id') or (reply.get('detail') or {}).get('ap_id') or ''
        match = re.search(r'([A-Z0-9]{6})', str(minted))
        if not match:
            raise Refused(f'the capture returned no AP-ID ({json.dumps(reply)[:200]}); read back {parent} first')
        ident, page_title = match[1].upper(), page_name(name)
    with _writable_store() as store:             # the authoritative commit, before any rendered content or link
        reports = ReportsStore(store, clock=clock)
        report_ap = f'[ap:{ident}]'
        if typed is not None:
            row = reports.open_report(
                report_ap, title=title, home_program=f"[ap:{home['core']}]" if home.get('core') else None,
                about_ref=_ap(home['subject']), trigger_kind=trigger, state='writing', brief_text=words,
                opened_by=by, words_since_at=last_landing, expected_version=int(typed['version']), now=now)
            briefs = [*prior, {'opened_at': now, 'opened_by': by, 'brief_text': words}]
        else:
            row = reports.open_report(
                report_ap, title=title, home_program=f"[ap:{home['core']}]" if home.get('core') else None,
                about_ref=_ap(home['subject']), trigger_kind=trigger, state='open', brief_text=words,
                opened_by=by, words_since_at=last_landing, now=now)
            briefs = [{'opened_at': now, 'opened_by': by, 'brief_text': words}]
        for page in humans:
            reports.add_link(report_ap, page, link_kind='human_page')
        for page in also_pages:
            reports.add_link(report_ap, page, link_kind='also_program')
    rest = '\n\n'.join(part for part in (
        await gather_words(wf, home, ident), _brief_blocks(briefs), briefing(ident, home['core']), tail) if part)
    address = phone_links_server.address(ident)
    head = _report_head(row, brief=_latest_brief(briefs), human=humans, also=also_pages, address=address)
    try:
        folder = await exporter.folder_for(about, token=ident)
    except Exception as error:  # noqa: BLE001
        raise Refused(f'the report page [ap:{ident}] exists, but its folder was not made ({error}): fix that and run '
                      f'open again with --reuse "[ap:{ident}]"') from None
    note = f'{head_block(head, ident=ident, file_line=_file_line(exporter.repo.path, folder, ident))}\n\n{rest.strip()}'
    params = {'node_handle': f'[ap:{ident}]', 'note': note, 'diff': 'none'}
    if page_title is not None:
        params.update(name=page_title, replace_emoji=True)
    await _call(wf, 'node', 'edit', params)
    cards = await _card_lines(wf, programs, {'id': ident, 'name': title, 'since': f'{L.eastern(now):%H:%M}',
                                             'created_at': row['created_at']})
    seat_sh = stable_entry('scripts/oc_seat.sh', origin=__file__)
    oc_sh = stable_entry('scripts/oc.sh', origin=__file__)
    kind = 'seat' if home['state'] == 'live' else 'desk_report'
    seat = f'bash {seat_sh} quick --agent {WRITER_AGENT} --socket "[ap:{ident}]" --kind {kind}'
    seat += f' --program "[ap:{home["core"]}]" --no-map' if home['state'] == 'live' else ''
    start_argv = ['bash', str(seat_sh), 'quick', '--agent', WRITER_AGENT, '--socket', f'[ap:{ident}]', '--kind', kind]
    if home['state'] == 'live':
        start_argv += ['--program', f'[ap:{home["core"]}]', '--no-map']
    start_argv += ['--row', 'RESEARCH.explain', '--no-wait']
    if receipt_out is not None:
        receipt_out.update(
            root=f"[ap:{home['core']}]" if home.get('core') else None,
            socket=f'[ap:{ident}]',
            report={'id': f'[ap:{ident}]', 'folder': os.path.abspath(str(folder)), 'start': start_argv},
        )
    lines += [f'🖼️ report [ap:{ident}] · {title} · being written',
              f'folder   {folder}', f'address  {address}',
              f'start    {seat} --row RESEARCH.explain --no-wait',
              f'land     bash {oc_sh} html land "[ap:{ident}]"']
    return lines + [line for line in cards if line.startswith('⚠️')]


def _body(rest: str) -> tuple[str, str]:
    """(the briefs before the briefing, whatever follows the briefing: a writer's Result, kept as written)."""
    at = rest.find(BRIEFING)
    if at < 0:
        return rest, ''
    cut = re.search(r'^## (?!How this page is written and landed)', rest[at:], re.M)
    return rest[:at], rest[at + cut.start():] if cut else ''


def _merge(old: list[str], new: list[str]) -> list[str]:
    return old + [item for item in new if item not in old]


# ----------------------------------------------------------------------------- the checks on the file

def check_page(folder: Path, ident: str) -> tuple[list[str], list[str]]:
    """(errors, warnings): index.html there and not empty, no file over 5 MB, its identifier and a <title> in it."""
    errors, warnings = [], []
    index = folder / 'index.html'
    if not index.is_file() or index.stat().st_size == 0:
        return [f'index.html is missing or empty in {folder}: write the page there'], warnings
    big = sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*')
                 if p.is_file() and p.stat().st_size > L.ARTIFACT_LIMIT)
    if big:
        errors.append(f'over 5 MB: {", ".join(big)}: keep it in the Library and link it from the page')
    text = index.read_text(encoding='utf-8', errors='replace')
    if f'[ap:{ident}]' not in text:
        errors.append(f'the page does not show its own identifier [ap:{ident}]: put it in its head, as text')
    if not re.search(r'<title>\s*[^<\s]', text, re.I):
        errors.append('the page has no <title>: give it one')
    if re.search(r'mermaid', text, re.I) and 'deterministicIds' not in text:
        warnings.append('Mermaid without deterministicIds: true (set it in mermaid.initialize)')
    return errors, warnings


# ----------------------------------------------------------------------------- the report's marked lead

class _LeadParser(HTMLParser):
    """Retain the first exact id="lead", tolerating unmatched and unclosed tags."""

    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = None
        self.stack = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        node = (tag, dict(attrs), [])
        if self.root is None:
            if node[1].get('id') != 'lead':
                return
            self.root = node
            if tag not in self.VOID:
                self.stack = [node]
                self.depth = 1
        elif self.depth:
            self.stack[-1][2].append(node)
            if tag not in self.VOID:
                self.stack.append(node)
                if tag == self.root[0]:
                    self.depth += 1

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == self.root[0]:
            self.depth -= 1
            if not self.depth:
                self.stack = []
                return
        # Formatting follows the nearest open match; the lead's own boundary is
        # counted separately, by its tag name only, even in malformed nesting.
        for at in range(len(self.stack) - 1, 0, -1):
            if self.stack[at][0] == tag:
                del self.stack[at:]
                break

    def handle_data(self, data):
        if self.depth:
            self.stack[-1][2].append(data)


_LEAD_DROP = {'script', 'style', 'svg', 'img', 'figure'}
_LEAD_BLOCKS = {'p', 'div', 'section', 'article', 'header', 'footer', 'aside', 'main', 'nav', 'details', 'summary',
                'table', 'tr', 'dl', 'dt', 'dd', 'figcaption', 'hr', 'li'}


def _lead_dropped(node) -> bool:
    return node[0] in _LEAD_DROP or 'mermaid' in (node[1].get('class') or '').split()


def _lead_usable(nodes) -> bool:
    return any(bool(node.strip()) if isinstance(node, str) else
               not _lead_dropped(node) and _lead_usable(node[2]) for node in nodes)


def _lead_plain(nodes) -> str:
    """Text for inline code or an ordinary pre paragraph, without diagram contents."""
    parts = []
    for node in nodes:
        if isinstance(node, str):
            parts.append(node)
        elif not _lead_dropped(node):
            text = _lead_plain(node[2])
            parts.append(f' {text} ' if node[0] in _LEAD_BLOCKS | {'br', 'pre', 'ul', 'ol', 'td', 'th'} else text)
    return ''.join(parts)


def _lead_escape(text: str) -> str:
    return re.sub(r'([\\*_`\[\]<])', r'\\\1', re.sub(r'\s+', ' ', text))


def _lead_join(parts) -> str:
    """Collapse prose whitespace at tag seams without inserting absent spaces."""
    out = ''
    for part in parts:
        if out.endswith('\n'):
            part = part.lstrip(' ')
        if part.startswith('\n'):
            out = out.rstrip(' ')
        if out.endswith(' ') and part.startswith(' '):
            part = part.lstrip(' ')
        out += part
    return out


def _lead_wrap(text: str, before: str, after: str) -> str:
    # Whitespace belongs outside emphasis/link delimiters so Markdown renders it.
    body = text.strip()
    if not body:
        return text
    left = text[:len(text) - len(text.lstrip())]
    right = text[len(text.rstrip()):]
    return left + before + body + after + right


def _lead_list(node, in_link: bool) -> str:
    tag, attrs, children = node
    start = (attrs.get('start') or '').strip()
    number = int(start) if re.fullmatch(r'[+-]?\d+', start) else 1
    parts = []
    for child in children:
        if not isinstance(child, str) and child[0] == 'li' and not _lead_dropped(child):
            marker = f'{number}.' if tag == 'ol' else '-'
            parts.append(_lead_render(child[2], in_link=in_link, marker=marker))
            number += 1
        else:
            content = _lead_render([child], in_link=in_link)
            if content:
                parts.append(content)
    return '\n'.join(parts)


def _lead_render(nodes, *, in_link=False, inline=False, marker=None) -> str:
    """Render blocks once, keeping inline edge spaces and a list item's child-list indentation."""
    blocks, buf = [], []

    def flush():
        text = _lead_join(buf)
        buf.clear()
        if not inline:
            text = re.sub(r'(?m)^( *)([#>+-]|\d+\.)',
                          lambda m: m[1] + (m[2][:-1] + r'\.' if m[2].endswith('.') else '\\' + m[2]), text)
        if text.strip():
            blocks.append((text, False))
        elif inline and text:
            blocks.append((text, False))

    def walk(items):
        for node in items:
            if isinstance(node, str):
                buf.append(_lead_escape(node))
                continue
            tag, attrs, children = node
            if _lead_dropped(node):
                continue
            if tag == 'br':
                buf.append('\n')
            elif tag in ('td', 'th'):
                buf.append(' ')
                walk(children)
                buf.append(' ')
            elif tag == 'code':
                text = ' '.join(_lead_plain(children).split())
                if text:
                    fence = '`' * (1 + max((len(m[0]) for m in re.finditer(r'`+', text)), default=0))
                    pad = ' ' if text.startswith('`') or text.endswith('`') else ''
                    buf.append(f'{fence}{pad}{text}{pad}{fence}')
            elif tag in ('strong', 'b', 'em', 'i', 'a'):
                text = _lead_render(children, in_link=in_link or tag == 'a', inline=True)
                if tag in ('strong', 'b', 'em', 'i'):
                    mark = '**' if tag in ('strong', 'b') else '*'
                    buf.append(_lead_wrap(text, mark, mark) if text.strip() else text)
                else:
                    url = (attrs.get('href') or '').strip()
                    if not in_link and re.match(r'^(?:https?|mailto):', url, re.I):
                        dest = f'<{url}>' if any(c in url for c in ' ()') else url
                        buf.append(_lead_wrap(text if text.strip() else _lead_escape(url), '[', f']({dest})'))
                    else:
                        buf.append(text)
            elif tag in ('ul', 'ol', 'blockquote', 'pre') or re.fullmatch(r'h[1-6]', tag):
                flush()
                if tag in ('ul', 'ol'):
                    text = _lead_list(node, in_link)
                elif tag == 'pre':
                    text = _lead_render([_lead_plain(children)], in_link=in_link)
                else:
                    text = _lead_render(children, in_link=in_link)
                    if text:
                        text = ('\n'.join('> ' + line for line in text.split('\n')) if tag == 'blockquote'
                                else '#### ' + text)
                if text:
                    blocks.append((text, tag in ('ul', 'ol')))
            elif tag in _LEAD_BLOCKS:
                flush()
                walk(children)
                flush()
            else:
                walk(children)

    walk(nodes)
    flush()
    if marker is not None:
        out = marker
        for i, (text, is_list) in enumerate(blocks):
            lines = [line for line in text.strip(' \n').splitlines() if line.strip()]
            if i == 0 and not is_list and lines:
                out += ' ' + lines.pop(0)
            out += ''.join(f'\n    {line}' for line in lines)
        return out
    texts = [text for text, _ in blocks]
    if inline:
        if len(texts) < 2:
            return ''.join(texts)
        return '\n\n'.join([texts[0].rstrip(), *(text.strip() for text in texts[1:-1]), texts[-1].lstrip()])
    return '\n\n'.join(text.strip(' \n') for text in texts if text.strip())


# @beacon[
#   id=oc-html@lead_markdown,
#   slice_labels=opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=Lift the first exact id="lead" into readable Markdown with lists and inline formatting; tolerate broken markup, omit diagrams and scripts, and distinguish no element (None) from no retained text ("").,
# ]
def lead_markdown(html: str) -> str | None:
    """The first marked lead: None when absent, "" when empty, otherwise Markdown."""
    parser = _LeadParser()
    parser.feed(html)
    parser.close()
    if parser.root is None:
        return None
    return _lead_render([parser.root]) if _lead_usable([parser.root]) else ''


# ----------------------------------------------------------------------------- the For-the-human line

# @beacon[
#   id=oc-html@project_human_link,
#   slice_labels=opc-cards-reports,opc-html-report,
#   kind=ast,
#   comment=Render one committed human_page link's landed HTML report line above Full record -> on a writable For-the-human Workflowy page, looking first and skipping frozen or archived pages; the page's text preserves its body and never decides report state.,
# ]
async def _project_human_link(wf, page: str, line: str, ident: str) -> str:
    """The report's line above the page's `Full record →` line (appended when it has none). Looked at first, never
    tried: a frozen or archived page is skipped. One edit; a page already carrying the identifier is left alone."""
    try:
        why = await writable(wf, page)
    except Refused as error:
        return f'skipped  For the human {page}: {error}'
    if why:
        return f'skipped  For the human {page}: {why}, so nothing was tried'
    _, note = await _read(wf, page)
    if f'[ap:{ident}]' in note:
        return f'linked   For the human {page} (already)'
    rows = note.split('\n')
    at = next((i for i, row in enumerate(rows) if row.lstrip().startswith('Full record →')), None)
    new = ('\n'.join(rows[:at] + [line, ''] + rows[at:]) if at is not None
           else f'{note.rstrip()}\n\n{line}' if note.strip() else line)
    await _call(wf, 'node', 'edit', {'node_handle': page, 'note': new, 'diff': 'none'})
    return f'linked   For the human {page}'


# ----------------------------------------------------------------------------- land

# @beacon[
#   id=oc-html@land_report,
#   slice_labels=opc-html-report,opc-basic,opc-export,opc-cards-reports,
#   kind=ast,
#   comment=oc.sh html land: read committed prog_reports row and live report note (preserving authored body, checking oc_landing.read_landing and extracting _writer_result), check index.html and extract lead (desk requires usable lead), resolve home via find_home (node.ancestors #prog-root/#git--none + sealed_now), publish via MemoryWriter under writer.lock (or direct lead.json write/unlink if #git--none; Queued -> exit 4), commit landing in ReportsStore via CAS, then render writable page (node.ancestors #frozen check), cards and For-the-human links.,
# ]
async def land_report(wf, ident: str, *, name=None, human=(), also=(), by=None, clock=time.time,
                      lock_wait=120.0, state_dir: Path | None = None) -> list[str]:
    """Land one report: checks, the durable artifact outcome (Queued exits 4 first), the committed typed landing,
    then one-way projections. A later metadata or projection failure does not undo earlier committed outcomes."""
    match = AP.fullmatch(_ap(ident))
    if not match:
        raise Refused('land takes the report\'s [ap:ID]')
    from engine.prog import ProgConflict
    from engine.prog.reports import ReportsStore
    ident, by, now = match[1].upper(), by or _caller(), clock()
    _require_migrated()
    report = _typed_report(f'[ap:{ident}]')
    if report is None:
        raise Refused(f'[ap:{ident}] is not a report the engine holds (no committed report row): open one with '
                      'oc.sh html open')
    page_title, note = await _read(wf, f'[ap:{ident}]')
    _, rest = _split(note)
    from oc_landing import read_landing
    has_result = read_landing(rest).state == 'result'
    new_name = ' '.join((name or '').split()) or None
    if new_name and len(new_name) > NAME_CHARS:
        raise Refused(f'--name is one line of 1 to {NAME_CHARS} characters ({len(new_name)} given)')
    title = new_name or report['title']
    renamed = bool(new_name) and new_name != report['title']
    exporter = _exporter(clock=clock)
    folder = oc_export.artifact_dir(exporter.repo.path, ident)
    if folder is None:
        raise Refused(f'no folder named {ident} in nexus-data: open made one; `oc.sh export dir "[ap:{ident}]"` '
                      'prints where it belongs')
    errors, warnings = check_page(folder, ident)
    if errors:
        raise Refused('\n'.join(['the page did not pass its checks; nothing was published:', *errors]))
    raw = (folder / 'index.html').read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        md = lead_markdown(raw.decode('utf-8', errors='replace'))
        lead_reason = 'no element with id="lead"' if md is None else 'it has no usable text' if not md else None
    except Exception as error:  # noqa: BLE001 — a lead must never stop an ordinary landing
        md, lead_reason = None, f'it could not be read ({error})'
    if lead_reason:
        if report['trigger_kind'] == 'desk':
            raise Refused(f'the page has no usable lead ({lead_reason}): put a short standalone summary in one '
                          '<section id="lead"> right under the head line (HTML REPORT [ap:JMH50D] §3 item 2); '
                          'nothing was published')
        warnings.append(f'lead     none: {lead_reason}; the card will show no explanation '
                        '(HTML REPORT [ap:JMH50D] §3 item 2)')
    address = phone_links_server.address(ident)
    line = report_line(title, ident, address)
    writer_result = _writer_result(rest, line)
    home = await find_home(wf, report['home_program']) if report.get('home_program') else {
        'core': None, 'state': 'none', 'git_none': False}
    humans = _merge(_links(report, 'human_page'), [_ap(page) for page in human])
    programs, also_pages = await _programs(wf, home,
                                           _merge(_links(report, 'also_program'), [_ap(a) for a in also]))
    out = [line, *(f'⚠️ {w}' for w in warnings)]
    lead_sha = None if lead_reason else digest
    lead_bytes = None
    if not lead_reason:
        data = {'schema': 1, 'markdown': md, 'chars': len(md), 'sha256': lead_sha,
                'at': datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        lead_bytes = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    # The artifact: lead.json rides the durable artifact request and is written ONLY under writer.lock. A Queued
    # request exits 4 here, with nothing landed in the engine.
    commit = None
    if home.get('git_none'):
        sidecar = folder / 'lead.json'
        if lead_reason:
            sidecar.unlink(missing_ok=True)
        else:
            try:
                old_lead = json.loads(sidecar.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                old_lead = None
            if not isinstance(old_lead, dict) or old_lead.get('sha256') != lead_sha or old_lead.get('markdown') != md:
                exporter.repo.write(sidecar.relative_to(exporter.repo.path).as_posix(), lead_bytes.encode('utf-8'))
        out.append(f"commit   none: [ap:{home['core']}] carries #git--none")
    else:
        from memory.gitwriter import MemoryWriter
        mem_state = (Path(state_dir) if state_dir is not None
                     else oc_export._memory_state_for_repo(exporter.repo)
                     or (exporter.repo.path.parent / 'memory-state'))
        rel_folder = folder.resolve().relative_to(exporter.repo.path).as_posix()
        mw = MemoryWriter(exporter.repo.path, mem_state)
        req = mw.submit(
            'artifact',
            f'artifact:{ident}',
            {
                'folder': rel_folder,
                'ident': ident,
                'title': title,
                'reason': f'oc.sh html land [ap:{ident}]',
                'lead_action': 'remove' if lead_reason else 'write',
                'lead_bytes': lead_bytes,
                'lead_sha256': lead_sha,
                'lead_markdown': md,
            },
        )
        done = mw.complete(req['id'], wait_s=lock_wait)
        raw_commit = done.get('commit')
        commit = None if raw_commit in (None, 'noop') else raw_commit
        out.append(f'commit   {commit[:12]}' if commit else 'commit   none: nothing changed since the last one')
    # The authoritative landing: one CAS transaction commits artifact, digest, provenance and every link. A repeated
    # landing whose committed row already holds exactly this artifact, title, links and writer result writes nothing;
    # an absent newly authored Result is never a request to erase the typed provenance.
    taker = (_latest_brief(report.get('briefs') or []) or {}).get('opened_by')
    writer_text = f'{by}, {"the taker itself" if taker == by else "a fresh writer"}'
    rel_index = (folder / 'index.html').resolve().relative_to(exporter.repo.path.resolve()).as_posix()
    latest = _latest_brief(report.get('briefs') or []) or {}
    provenance_ok = writer_result is None or writer_result == latest.get('writer_result_text')
    no_op = (report.get('state') == 'landed' and commit is None and not renamed
             and humans == _links(report, 'human_page') and also_pages == _links(report, 'also_program')
             and digest == report.get('html_sha256') and rel_index == report.get('artifact_path') and provenance_ok)
    if no_op:
        landed_row = report
    else:
        links = [(page, 'human_page') for page in humans] + [(page, 'also_program') for page in also_pages]
        try:
            with _writable_store() as store:
                landed_row = ReportsStore(store, clock=clock).land_report(
                    f'[ap:{ident}]', artifact_path=rel_index, html_sha256=digest, landed_by=writer_text,
                    title=new_name if renamed else None, links=links, writer_result_text=writer_result, now=now,
                    expected_version=int(report['version']))
        except ProgConflict as error:
            raise Refused(f'the artifact step finished ({out[-1].strip()}), but the report metadata did not commit '
                          f'({error}); run land again') from None
    # The page: the whole note is rendered from the landed row (head plus the one-way body, and a one-line Result
    # only when the page carries none), then compared with the live view; drift left by an earlier failed edit is
    # repaired here. The live page supplies the writer's body only, never report state.
    was_landed = report.get('landed_at') is not None
    pending = report.get('state') != 'landed'
    head = _report_head(landed_row, brief=None, human=humans, also=also_pages, address=address)
    body = rest.strip() + ('' if has_result else f'\n\n## Result\n\n{line}')
    file_line = _file_line(exporter.repo.path, folder, ident)
    desired = f'{head_block(head, ident=ident, file_line=file_line)}\n\n{body.strip()}'
    name_drift = L.plain_title(page_title) != page_name(title)
    why = await writable(wf, f'[ap:{ident}]')
    if why:
        out.append(f'⚠️ page     [ap:{ident}] is {why}: left as it is')
    elif desired != note or name_drift:
        params = {'node_handle': f'[ap:{ident}]', 'diff': 'none', 'note': desired}
        if name_drift:
            params.update(name=page_name(title), replace_emoji=True)
        await _call(wf, 'node', 'edit', params)
        out.append(f'page     [ap:{ident}] · ' + ('updated' if was_landed else 'landed'))
    out += await _card_lines(wf, programs, {'id': ident, 'name': title, 'address': address,
                                            'created_at': landed_row['created_at']},
                             skip_if_first=not (pending or commit or renamed))
    for page in humans:
        out.append(await _project_human_link(wf, page, line, ident))
    if not probe(ident):
        out.append(f'⚠️ address  {address} does not answer yet (the phone-links server on :{phone_links_server.PORT})')
    out.append(f"next     {_next(landed_row['trigger_kind'], home, ident, line)}")
    return out


def _next(trigger, home, ident, line) -> str:
    if trigger == 'desk':
        return 'nothing more: the Desk card shows it'
    root = f"[ap:{home['core']}]" if home.get('core') else '[ap:‹ROOT›]'
    if trigger == 'stop':
        return f'oc.sh card "{root}" --result-file R --report "[ap:{ident}]"   (R holds the result; the done call names it)'
    if trigger == 'wave':
        return (f'mention it in your next progress line: oc.sh card "{root}" --progress-file P'
                f'   (P includes: HTML report [ap:{ident}])')
    if trigger == 'discretion':
        return f'tell the Manager once: oc.sh steer --manager --writes --file -   (this line: {line})'
    return 'give Dan the line above: it opens your answer'


# ----------------------------------------------------------------------------- the CLI

def parser() -> argparse.ArgumentParser:
    from oc_common import prose_flag
    p = argparse.ArgumentParser(prog='oc.sh html', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='verb', required=True)
    o = sub.add_parser('open', help='open (or take up again) one HTML report')
    o.add_argument('--about', required=True, help='[ap:X]: what the report explains; its program is the home')
    prose_flag(o, '--name', required=True, help=f'the report\'s name, {NAME_CHARS} characters at most')
    o.add_argument('--trigger', required=True, choices=TRIGGERS)
    o.add_argument('--brief-file', help="what only the taker holds, a UTF-8 file; '-' = standard input. Optional at "
                   'stop and wave (none: one standing line); required at discretion, request and desk')
    o.add_argument('--under', help='[ap:page]: where the report page sits when its home takes no write')
    o.add_argument('--reuse', help='[ap:ID]: take an existing report up again (nothing minted)')
    o.add_argument('--json', action='store_true',
                   help='emit one compact Contract C JSON receipt as the last line of stdout')
    land = sub.add_parser('land', help='check the page and publish it: page, cards, For-the-human pages, Git')
    land.add_argument('report', help='[ap:ID]')
    prose_flag(land, '--name', help='a new name for the report')
    for verb in (o, land):
        verb.add_argument('--human', action='append', default=[], help='[ap:…] a For-the-human page; repeatable')
        verb.add_argument('--also', action='append', default=[], help='[ap:…] another program; repeatable')
    return p


async def _run(args, receipt_out: dict | None = None) -> list[str]:
    from oc_common import WorkflowyHTTP, read_text_source
    async with WorkflowyHTTP() as wf:
        if args.verb == 'open':
            brief = '' if args.brief_file is None else read_text_source(args.brief_file, strip=False, allow_empty=True)
            return await open_report(wf, about=args.about, name=args.name, trigger=args.trigger, brief=brief,
                                     human=args.human, also=args.also, under=args.under, reuse=args.reuse,
                                     receipt_out=receipt_out)
        return await land_report(wf, args.report, name=args.name, human=args.human, also=args.also)


def main(argv=None) -> int:
    import oc_receipt
    from engine.store import ProgConflict, ProgNotMigrated, StoreError
    from memory.gitwriter import Queued
    args = parser().parse_args(argv)
    want_json = bool(getattr(args, 'json', False))
    receipt_out: dict = {}
    try:
        lines = asyncio.run(_run(args, receipt_out=receipt_out if want_json else None))
    except Queued as queued:
        print(f'queued · {queued.identity}', flush=True)
        if want_json:
            oc_receipt.emit_receipt('queued', request_id=queued.request_id, identity=queued.identity)
        return 4
    except ProgNotMigrated as error:
        print(f'❌ {error}', file=sys.stderr, flush=True)
        if want_json:
            oc_receipt.emit_receipt('failed', error=oc_receipt.make_error(error))
        return 75
    except (ProgConflict, StoreError) as error:
        print(f'❌ oc.sh html {args.verb}: {error}', file=sys.stderr, flush=True)
        if want_json:
            oc_receipt.emit_receipt('failed', error=oc_receipt.make_error(error))
        return 1
    except Refused as error:
        print(f'❌ {error}', file=sys.stderr, flush=True)
        if want_json:
            oc_receipt.emit_receipt('failed', error=oc_receipt.make_error(error))
        return 1
    except (OSError, RuntimeError, ValueError, oc_export.NotSetUp) as error:
        print(f'❌ oc.sh html {args.verb}: {error}', file=sys.stderr, flush=True)
        if want_json:
            oc_receipt.emit_receipt('failed', error=oc_receipt.make_error(error))
        return 1
    print('\n'.join(lines), flush=True)
    if want_json:
        oc_receipt.emit_receipt('ok', **receipt_out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
