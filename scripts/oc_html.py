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

land checks index.html, copies its marked lead to lead.json (missing or empty: warn; desk: refuse), commits the folder
(Exporter.commit_artifact, under the export's lock), marks the page landed,
puts the landed line on the card(s) and on each For-the-human page that can still be written (looked at first, never
tried), checks the address answers, and prints the report's line first. Run again, it repeats nothing already done.

Spec: [ap:7KCEA8] rev 2, page B §1 and §6, as amended by rev 2.1 [ap:ZE2IP8] §3; the contract is page D §1, locked
by DECISION [ap:OHVTJN] and amended by DECISION [ap:QXASD1].
Exit 0 done (warnings included) · 1 refused or a failed check, nothing published · 2 bad use.
"""
from __future__ import annotations

import argparse
import asyncio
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
STAMP = r'\d{4}-\d\d-\d\d \d\d:\d\d'
AP = re.compile(r'\[ap:([A-Za-z0-9]{6})\]')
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
    """Refused, or a failed check: nothing was published (exit 1)."""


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
    """(name, note) of a live page; the client hands the note back after a newline, so it is stripped of them."""
    name, note = await wf.read_note(handle)
    return name or '', (note or '').strip('\n')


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
        return f"{FIRST}being written since {head['since']} · opened by {head['opened_by']} · trigger: {head['trigger']}"
    line = f"{FIRST}landed {head['landed']} · written by {head['writer']} · trigger: {head['trigger']}"
    line += f" · updated {head['updated']}" if head.get('updated') else ''
    return line + (f" · being written since {head['since']}" if head.get('since') else '')


# @beacon[
#   id=oc-html@read_head,
#   slice_labels=opc-cards-reports,opc-html-report,
#   kind=ast,
#   comment=Parse an HTML report Workflowy page's **HTML report** header, trigger, landed/since stamps, About/Home/For the human/Also on/Address links, and latest --reuse taker from prose.,
# ]
def read_head(note: str) -> dict | None:
    """The door's head, as data; None when the note does not open with one."""
    lines = note.split('\n')
    if not lines or not lines[0].startswith(FIRST):
        return None
    first = lines[0]
    head = {'about': None, 'home': None, 'human': [], 'also': [], 'address': None, 'landed': None, 'writer': None,
            'updated': None, 'since': None, 'opened_by': None,
            'trigger': (re.search(r' · trigger: (\w+)', first) or [None, None])[1]}
    if landed := re.match(rf'{re.escape(FIRST)}landed ({STAMP}) · written by (.+?) · trigger: ', first):
        head.update(landed=landed[1], writer=landed[2])
        head['updated'] = (re.search(rf' · updated ({STAMP})', first) or [None, None])[1]
        head['since'] = (re.search(rf' · being written since ({STAMP})$', first) or [None, None])[1]
    elif opened := re.match(rf'{re.escape(FIRST)}being written since ({STAMP}) · opened by (.+?) · trigger: ', first):
        head.update(since=opened[1], opened_by=opened[2])
    for line in lines[1:]:
        key, sep, value = line.partition(' → ')
        if not sep:
            if not line.strip():
                break
            continue
        if key in ('About', 'Home', 'Address'):
            head[key.lower()] = value.strip()
        elif key == 'For the human':
            head['human'].append(value.strip())
        elif key == 'Also on':
            head['also'].append(value.strip())
    # The latest taker: the opener of the last --reuse (its brief's heading), else the first line's opener.
    reused = re.findall(r'^## Brief · .+? · opened by (.+)$', note, re.M)
    head['taker'] = reused[-1] if reused else head['opened_by']
    return head


def head_block(head: dict, *, ident: str, file_line: str) -> str:
    lines = [first_line(head), f"About → {head['about']}"]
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


def _name_of(page_title: str) -> str:
    """The report's name from its page's title (AP-ID, emoji run, prefix and tags left out)."""
    return re.sub(r'^.*?HTML report · ', '', L.plain_title(page_title)).strip()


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


def _briefs(note: str) -> str:
    """A report page's briefs (its `## Brief` sections, up to the briefing): the words its taker quoted."""
    return _body(_drop_words(_split(note)[1]))[0]


# @beacon[
#   id=oc-html@gather_words,
#   slice_labels=opc-html-report,opc-basic,opc-cards-reports,
#   kind=ast,
#   comment=The report page's list of Dan's words (D §1.1 as leg 6 amends it), which open writes between the head and the brief: one whole-tree scry of the home program (a nested program and completed nodes left out) finds his ↪ Follow-up and Ruling nodes and the recorded steers whose label is his (oc_steer.dans_words), dated by createdAt. Since the program's last landed report (the report heads in its tree, and the card's Reports part), newest first, each marked when another report's brief quotes its handle or it sits under another report's page; older ones on one Earlier line. Never stops an open: a tree it cannot read is said in the section.,
# ]
async def gather_words(wf, home: dict, ident: str) -> str:
    """The section `## Dan's words since the last report` for report `ident` ('' when the page has no home program).
    Never raises: what could not be read is said in the section, and the open goes on."""
    if not home.get('core') or not home.get('root'):
        return ''
    try:
        lines = await _gather(wf, home, ident)
    except Exception as error:  # noqa: BLE001 — the gather never stops an open
        lines = [f'Not gathered ({str(error)[:160]}): find his follow-ups, rulings and recorded steers yourself '
                 '(HTML REPORT [ap:JMH50D] section 2, item 3).']
    return '\n'.join([WORDS, '', *lines])


async def _gather(wf, home: dict, ident: str) -> list[str]:
    import oc_steer
    core = home['core']
    answer = await _call(wf, 'node', 'scry', {'root_handle': home['root']['id'], 'size_limit': 2 ** 63 - 1,
                                              'allow_anchor_dock': True})
    if answer.get('export_root_children_status', 'complete') != 'complete':
        raise RuntimeError("the program's tree came back incomplete")
    reports, words = {}, []                       # this program's report pages (ID → note); his messages

    def walk(nodes, under):
        for node in nodes:
            name = node.get('name') or ''
            if node.get('completed') or L.is_program_root(name):
                continue                          # done with; or another program's
            note, own = node.get('note') or '', L.ap_of(name)
            head = read_head(note) if L.has_tag(name, TAG) else None
            if head is not None:                  # a report page: this program's when it is home or also on it
                ours = bool(own) and f'[ap:{core}]' in [head.get('home'), *head.get('also', [])]
                if ours:
                    reports[own] = note
                walk(node.get('children') or [], own if ours else under)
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
    for item in ((ProgramCards().load(core) or {}).get('reports') or {}).get('items') or []:
        other = item.get('id')                    # a report of this program opened --under a page elsewhere
        if other and other not in reports:
            try:
                _, note = await _read(wf, f'[ap:{other}]')
            except Exception:  # noqa: BLE001 — a report page gone is no report
                continue
            if read_head(note):
                reports[other] = note
    heads = {r: read_head(n) or {} for r, n in reports.items()}
    landed = [(h.get('updated') or h.get('landed'), r) for r, h in heads.items() if h.get('landed')]
    last = max(landed) if landed else None        # (its time, its ID): the newest landing, a --reuse's own included
    briefs = {r: _briefs(n) for r, n in reports.items() if r != ident}
    words.sort(key=lambda w: w['at'], reverse=True)
    since, earlier = [], []
    for w in words:                               # to the minute, as the heads give a landing
        (since if last is None or _stamp(w['at']) >= last[0] else earlier).append(w)

    def line(w):
        took = [f'[ap:{r}]' for r, text in briefs.items() if w['handle'] in text]
        marks = [f"quoted in the brief of {', '.join(took)}"] if took else []
        if w['under'] and w['under'] != ident:
            marks.append(f"sent to the writer of [ap:{w['under']}]")
        return ' · '.join([f"- {_stamp(w['at'])}", w['handle'], w['kind'], *([w['text']] if w['text'] else []),
                           *marks])

    if last is None:
        first = ('No report of this program has landed yet: all of his recorded follow-ups, rulings and steers in '
                 'this program, newest first.' if words else 'None on record in this program.')
    elif since:
        first = (f'Since [ap:{last[1]}] landed ({last[0]}), newest first: his recorded follow-ups, rulings and '
                 'steers in this program.')
    else:
        first = f'None since [ap:{last[1]}] landed ({last[0]}).'
    lines = [first, *(line(w) for w in since)]
    if earlier:
        lines += ['', 'Earlier, before it landed: ' + ' · '.join(f"{_stamp(w['at'])} {w['handle']}" for w in earlier)]
    return lines


# ----------------------------------------------------------------------------- the card lines

# @beacon[
#   id=oc-html@_card_lines,
#   slice_labels=opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=The report-to-card seam: read the report Anchor Point's own createdAt once from the cache and carry optional created_at through the existing card item. Never infer creation from open reuse publication or file clocks; unavailable metadata stays optional. Update live cards only and skip identical retained items on repeated landing.,
# ]
async def _card_lines(wf, programs: list[tuple[str, str]], item: dict, *, skip_if_first=False) -> list[str]:
    """Put one report on its live cards with its own immutable createdAt from one cache read.

    Creation is never inferred from the open/reuse or publication clock. Missing
    metadata remains optional; the card writer preserves any known prior value.
    The legacy skip_if_first flag skips an identical retained item anywhere in
    the creation-sorted list, so re-landing an older report stays a no-op.
    """
    out, cards = [], ProgramCards()
    if any(state == 'live' for _, state in programs):
        try:
            report = (await _call(wf, 'node', 'scry', {'root_handle': f"[ap:{item['id']}]", 'depth': 0})).get('root') or {}
            created = report.get('createdAt')
            if isinstance(created, (int, float)) and not isinstance(created, bool):
                datetime.fromtimestamp(created, timezone.utc)
                item = {**item, 'created_at': created}
        except Exception:  # Metadata is optional; never substitute another clock or block publication.
            pass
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
#   comment=Prepare the existing HTML report page folder card lines and exact start receipt using stable launchers; choose kind seat for a live program or desk_report without one. Preserve home brief and reuse rules Dan's gathered words and existing output shape.,
# ]
async def open_report(wf, *, about: str, name: str, trigger: str, brief: str, human=(), also=(), under=None,
                      reuse=None, by=None, clock=time.time, receipt_out: dict | None = None) -> list[str]:
    """Open a human-kind report (or take it up again); returns the printed lines. Raises Refused before anything is written."""
    name = ' '.join((name or '').split())
    if not name or len(name) > NAME_CHARS:
        raise Refused(f'--name is one line of 1 to {NAME_CHARS} characters ({len(name)} given)')
    if trigger not in TRIGGERS:
        raise Refused(f'--trigger is one of {", ".join(TRIGGERS)}')
    if not (brief or '').strip() and trigger not in ('stop', 'wave'):
        raise Refused('the brief is empty: a report at your discretion names its DECISION, and one on request carries '
                      'his words; a Desk report carries its card')
    home = await find_home(wf, about)
    if home['state'] != 'live' and not under:
        raise Refused(f'no report page can sit under its home: {home["why"]}. Add --under "[ap:‹a page that takes a '
                      'write›]" (your own result page, say); its file still goes to the right folder.')
    programs, also_cores = await _programs(wf, home, list(also))
    exporter = _exporter(wf, clock)              # the export set up, and the address composable: before any write
    phone_links_server.address('AAAAAA')
    by = by or _caller()
    now = clock()
    lines = []
    reused = _ap(reuse) if reuse else None
    for child in home['children']:               # a live home's direct children (none otherwise)
        note = child.get('note') or ''
        if (L.has_tag(child.get('name'), TAG) and (reused is None or reused not in child['name'])
                and 'being written since' in note.split('\n', 1)[0]):
            since = (re.search(rf'being written since ({STAMP})', note) or [None, '?'])[1]
            lines.append(f"⚠️ already open: [ap:{L.ap_of(child['name'])}] · {_name_of(child['name'])} · being "
                         f"written since {since}")
    parent = under or (home['root'] or {}).get('id')
    words = (brief or '').strip() or NO_BRIEF.format(trigger=trigger)
    if reuse:
        if not AP.fullmatch(reused):
            raise Refused('--reuse takes the report\'s [ap:ID]')
        ident = AP.fullmatch(reused)[1].upper()
        page_title, note = await _read(wf, f'[ap:{ident}]')
        old = read_head(note)
        if old is None or not L.has_tag(page_title, TAG):
            raise Refused(f'--reuse [ap:{ident}] is not a report page opened by oc.sh html')
        head = {**old, 'since': _stamp(now), 'trigger': trigger, **({} if old.get('landed') else {'opened_by': by})}
        briefs, tail = _body(_drop_words(_split(note)[1]))
        dated = f'## Brief · {_stamp(now)} · opened by {by}' if briefs.strip() else '## Brief'
        rest = '\n\n'.join(part for part in (await gather_words(wf, home, ident), briefs.strip(),
                                             f'{dated}\n\n{words}', briefing(ident, home['core']), tail.strip()) if part)
    else:
        try:
            reply = await _call(wf, 'anchor', 'point.capture', {
                'parent_handle': parent, 'name': page_name(name), 'tags': [TAG], 'ap_id': 'auto', 'record_kind': 'human',
                'content': f'{FIRST}being written since {_stamp(now)} · opened by {by} · trigger: {trigger}'})
        except Exception as error:  # noqa: BLE001 — never retried blindly: read back first
            raise Refused(f'the report page capture under {parent} failed or its outcome is unknown ({error}): read '
                          'that page\'s children before running open again; a page already made is taken up with '
                          '--reuse "[ap:‹its ID›]"') from None
        minted = reply.get('ap_id') or (reply.get('detail') or {}).get('ap_id') or ''
        match = re.search(r'([A-Z0-9]{6})', str(minted))
        if not match:
            raise Refused(f'the capture returned no AP-ID ({json.dumps(reply)[:200]}); read back {parent} first')
        ident, page_title, head = match[1], page_name(name), {'landed': None, 'since': _stamp(now), 'opened_by': by,
                                                              'trigger': trigger, 'human': [], 'also': []}
        rest = '\n\n'.join(part for part in (await gather_words(wf, home, ident), f'## Brief\n\n{words}',
                                             briefing(ident, home['core'])) if part)
    address = phone_links_server.address(ident)
    head.update(about=_ap(home['subject']), home=f"[ap:{home['core']}]" if home['core'] else None, address=address,
                human=_merge(head.get('human') or [], [_ap(h) for h in human]),
                also=_merge(head.get('also') or [], also_cores))
    try:
        folder = await exporter.folder_for(about, token=ident)
    except Exception as error:  # noqa: BLE001
        raise Refused(f'the report page [ap:{ident}] exists, but its folder was not made ({error}): fix that and run '
                      f'open again with --reuse "[ap:{ident}]"') from None
    note = f'{head_block(head, ident=ident, file_line=_file_line(exporter.repo.path, folder, ident))}\n\n{rest.strip()}'
    await _call(wf, 'node', 'edit', {'node_handle': f'[ap:{ident}]', 'note': note, 'diff': 'none'})
    cards = await _card_lines(wf, programs, {'id': ident, 'name': _name_of(page_title) or name,
                                             'since': f'{L.eastern(now):%H:%M}'})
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
    lines += [f'🖼️ report [ap:{ident}] · {_name_of(page_title) or name} · being written',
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
#   id=oc-html@link_human,
#   slice_labels=opc-cards-reports,opc-html-report,
#   kind=ast,
#   comment=Insert the landed HTML report line immediately above Full record -> on a writable For the human Workflowy page, skipping frozen, archived, or already-linked pages.,
# ]
async def link_human(wf, page: str, line: str, ident: str) -> str:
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
#   comment=oc.sh html land: checks index.html and extracts its lead before any write (desk requires a usable lead); submits a durable S10.2 artifact request carrying lead.json bytes (or removal) through MemoryWriter so lead.json is written and committed only under Repo.foreground() writer.lock (timeout raises Queued -> exit 4 with the request standing). Marks the head landed or updated and adds Result unless read_landing already sees a current Result; frozen or archived pages stay untouched. Updates live cards and writable human pages and checks the address; identical repeated landings repeat nothing.,
# ]
async def land_report(wf, ident: str, *, name=None, human=(), also=(), by=None, clock=time.time,
                      lock_wait=120.0, state_dir: Path | None = None) -> list[str]:
    """Land one report and its lead.json via durable artifact request; check and desk-lead refusals precede every write."""
    match = AP.fullmatch(_ap(ident))
    if not match:
        raise Refused('land takes the report\'s [ap:ID]')
    ident, by, now = match[1].upper(), by or _caller(), clock()
    page_title, note = await _read(wf, f'[ap:{ident}]')
    head = read_head(note)
    if head is None or not L.has_tag(page_title, TAG):
        raise Refused(f'[ap:{ident}] is not a report page opened by oc.sh html (no head, or no #{TAG})')
    new_name = ' '.join((name or '').split()) or None
    if new_name and len(new_name) > NAME_CHARS:
        raise Refused(f'--name is one line of 1 to {NAME_CHARS} characters ({len(new_name)} given)')
    title = new_name or _name_of(page_title)
    exporter = _exporter(clock=clock)
    folder = oc_export.artifact_dir(exporter.repo.path, ident)
    if folder is None:
        raise Refused(f'no folder named {ident} in nexus-data: open made one; `oc.sh export dir "[ap:{ident}]"` '
                      'prints where it belongs')
    errors, warnings = check_page(folder, ident)
    if errors:
        raise Refused('\n'.join(['the page did not pass its checks; nothing was published:', *errors]))
    raw = (folder / 'index.html').read_bytes()
    try:
        md = lead_markdown(raw.decode('utf-8', errors='replace'))
        lead_reason = 'no element with id="lead"' if md is None else 'it has no usable text' if not md else None
    except Exception as error:  # noqa: BLE001 — a lead must never stop an ordinary landing
        md, lead_reason = None, f'it could not be read ({error})'
    if lead_reason:
        if head.get('trigger') == 'desk':
            raise Refused(f'the page has no usable lead ({lead_reason}): put a short standalone summary in one '
                          '<section id="lead"> right under the head line (HTML REPORT [ap:JMH50D] §3 item 2); '
                          'nothing was published')
        warnings.append(f'lead     none: {lead_reason}; the card will show no explanation '
                        '(HTML REPORT [ap:JMH50D] §3 item 2)')
    address = head.get('address') or phone_links_server.address(ident)
    line = report_line(title, ident, address)
    home = await find_home(wf, head['home']) if head.get('home') else {'core': None, 'state': 'none',
                                                                      'git_none': False}
    programs, also_cores = await _programs(wf, home, _merge(head.get('also') or [], [_ap(a) for a in also]))
    out = [line, *(f'⚠️ {w}' for w in warnings)]
    lead_sha = None if lead_reason else hashlib.sha256(raw).hexdigest()
    lead_bytes = None
    if not lead_reason:
        data = {'schema': 1, 'markdown': md, 'chars': len(md), 'sha256': lead_sha,
                'at': datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        lead_bytes = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    # The commit: lead.json rides the durable artifact request and is written ONLY under writer.lock.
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
        rel_folder = folder.resolve().relative_to(exporter.repo.path.resolve()).as_posix()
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
    # The report page: landed (or updated); its name; a one-line Result when it has none.
    pending = not head.get('landed') or bool(head.get('since'))
    renamed = bool(new_name) and new_name != _name_of(page_title)
    humans = _merge(head['human'], [_ap(h) for h in human])
    alsos = _merge(head.get('also') or [], also_cores)
    _, rest = _split(note)
    from oc_landing import read_landing
    has_result = read_landing(rest).state == 'result'
    why = await writable(wf, f'[ap:{ident}]')
    if why:
        out.append(f'⚠️ page     [ap:{ident}] is {why}: left as it is')
    elif pending or commit or renamed or humans != head['human'] or alsos != head['also'] or not has_result:
        kind = 'the taker itself' if head.get('taker') == by else 'a fresh writer'
        new_head = {**head, 'landed': head.get('landed') or _stamp(now), 'since': None, 'human': humans,
                    'also': alsos, 'writer': f'{by}, {kind}' if pending or not head.get('writer') else head['writer'],
                    'updated': _stamp(now) if head.get('landed') and (pending or commit) else head.get('updated')}
        body = rest.strip() + ('' if has_result else f'\n\n## Result\n\n{line}')
        file_line = _file_line(exporter.repo.path, folder, ident)
        params = {'node_handle': f'[ap:{ident}]', 'diff': 'none',
                  'note': f'{head_block(new_head, ident=ident, file_line=file_line)}\n\n{body.strip()}'}
        if renamed:
            params.update(name=page_name(new_name), replace_emoji=True)
        await _call(wf, 'node', 'edit', params)
        out.append(f'page     [ap:{ident}] · ' + ('updated' if head.get('landed') else 'landed'))
    out += await _card_lines(wf, programs, {'id': ident, 'name': title, 'address': address},
                             skip_if_first=not (pending or commit or renamed))
    for page in humans:
        out.append(await link_human(wf, page, line, ident))
    if not probe(ident):
        out.append(f'⚠️ address  {address} does not answer yet (the phone-links server on :{phone_links_server.PORT})')
    out.append(f"next     {_next(head.get('trigger'), home, ident, line)}")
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
