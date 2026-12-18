"""The App's live Program Core card reads, built straight from Room for each request.

There is no builder, publication, revision, cache or second grouping rule here: every call reads
Room's own program, card, report and mark rows for that request, and any failed read raises
``CardReadError`` by name. A fact Room does not record (a seal's kind or outcome, a reopened core,
the retired seal queue) answers ``None``; it is never reconstructed from history.
"""
from __future__ import annotations

from pathlib import Path
import sys
import time

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import program_cards
from engine.room import Room
from pane_room import drain_marks, drain_programs

SCHEMA_VERSION = 1


class CardReadError(RuntimeError):
    """A Room read behind a card answer failed; there is no substitute answer."""

    code = 'card_read_failed'

    def __init__(self, what: str, answer: object):
        self.what = what
        self.answer = answer
        error = answer.get('error') if isinstance(answer, dict) else None
        self.error = error if isinstance(error, dict) else None
        self.error_code = self.error.get('code') if self.error else None
        super().__init__(f"Room {what} could not answer: {error or 'invalid answer envelope'}")


def _optional_data(answer: object, what: str):
    """An honest absent row answers None; every other failure is named."""
    if isinstance(answer, dict) and answer.get('ok'):
        return answer.get('data')
    if isinstance(answer, dict) and (answer.get('error') or {}).get('code') == 'not_found':
        return None
    raise CardReadError(what, answer)


def _core(handle) -> str:
    return program_cards.core_of(handle)


def _star_core(subject) -> str:
    return program_cards.core_of(str(subject).removeprefix('program:'))


def _starred(room: Room) -> list[dict]:
    """Program star rows in the order their marks were set, paged by Room's keyset cursor."""
    rows, _ = drain_marks(room, 'star', subject_prefix='program:')
    return sorted(rows, key=lambda row: (row.get('set_at') or 0, row.get('subject') or ''))


def _card(room: Room, core: str):
    """One program's card in the card module's own display shape, or None when no card is recorded."""
    data = _optional_data(room.card(f'[ap:{core}]'), f'card({core})')
    return program_cards.typed_card(data) if data is not None else None


def _entry(core: str, row: dict | None, card: dict | None, *, starred: bool) -> dict:
    """One program as Room records it; no group, reason or liveness is derived here."""
    if row is None:
        return {'core': core, 'root': f'[ap:{core}]', 'title': core, 'kind': None, 'shows': None,
                'lifecycle': None, 'sealed': None, 'sealed_at': None, 'sealed_by': None,
                'pause': None, 'starred': starred, 'card': card}
    pause = None
    if row.get('shows') == 'paused':
        pause = {'in_force': True, 'until': row.get('paused_until'), 'why': row.get('pause_why'),
                 'ref': row.get('pause_ref')}
    return {'core': core, 'root': row.get('id'), 'title': row.get('title') or core,
            'kind': row.get('kind'), 'shows': row.get('shows'), 'lifecycle': row.get('lifecycle'),
            'sealed': row.get('lifecycle') == 'sealed', 'sealed_at': row.get('sealed_at'),
            'sealed_by': row.get('sealed_by'), 'pause': pause, 'starred': starred,
            'card': program_cards.display_card(card, row) if card is not None else None}


def _hub_seals(programs: dict[str, dict]) -> dict:
    """Sealed programs from Room's recorded rows; reopened, seal kind/outcome and the queue are not recorded."""
    sealed = {core: {'sealed_at': row.get('sealed_at'), 'sealed_by': row.get('sealed_by')}
              for core, row in programs.items() if row.get('lifecycle') == 'sealed'}
    return {'sealed': sealed, 'reopened': None, 'queue': None, 'scan_as_of': None}


# @beacon[
#   id=opc-pane@pane_program_cards.seal_block,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The program-seal answer's seal facts read from Room's program rows at the request: sealed cores with sealed_at and sealed_by, the recorded facts. A seal kind/outcome, a reopened core and the retired seal queue are not recorded by Room and answer None; a failed Room read raises CardReadError with the core's error code, never an empty seal set.,
# ]
def seal_block(room: Room) -> dict:
    """Sealed programs from Room; facts Room does not record answer None, never a guess."""
    rows, _ = drain_programs(room, include_sealed=True)
    return _hub_seals({_core(row['id']): row for row in rows})


# @beacon[
#   id=opc-pane@pane_program_cards.snapshot,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The V1 card page built live for one request: starred programs in star order from Room.marks, each joined to Room.programs(include_sealed=True) and a direct Room.card read via _card/typed_card (bypassing ProgramCards.load, so Room.card's 100-owed and 10-report caps without briefs apply), with display_card called only when the program row is present and skipped when row is None, plus the seal block. Zero publication, revision, positions, migration gate or private grouping rule; a stale star with no recorded program or card is skipped, and a failed read raises CardReadError.,
# ]
def snapshot(room: Room) -> dict:
    """Every starred program the card page can show, built from Room for this request."""
    rows, _ = drain_programs(room, include_sealed=True)
    by_core = {_core(row['id']): row for row in rows}
    programs, cores = {}, []
    for star in _starred(room):
        core = _star_core(star['subject'])
        if core in programs:
            continue
        row = by_core.get(core)
        card = _card(room, core)
        if row is None and card is None:
            continue
        programs[core] = _entry(core, row, card, starred=True)
        cores.append(core)
    return {'schemaVersion': SCHEMA_VERSION, 'as_of': time.time(), 'cores': cores,
            'programs': programs,
            'card_cores': [core for core, entry in programs.items() if entry['card'] is not None],
            'seals': _hub_seals(by_core)}


def program_card(room: Room, core) -> dict:
    """One program's entry for ``?core=``: Room's row and card, or an honest unjudged entry."""
    identity = _core(core)
    row = _optional_data(room.program(f'[ap:{identity}]'), f'program({identity})')
    card = _card(room, identity)
    starred = any(_star_core(star['subject']) == identity for star in _starred(room))
    return _entry(identity, row, card, starred=starred)


# @beacon[
#   id=opc-pane@pane_program_cards.progress,
#   slice_labels=opc-cards-reports,opc-programs,opc-pane,
#   kind=ast,
#   comment=The listed programs' progress and report items read directly from Room.card via _card and program_cards.typed_card (bypassing ProgramCards.load, inheriting Room.card's 10-report cap without briefs so writing-report by is None, with no Room.program read and no display_card call): no per-core Store read, no JSON fallback, no cache; an absent card adds no line and a failed read raises CardReadError with the core's error code.,
# ]
def progress(room: Room, cores) -> dict:
    """The listed programs' progress lines and report items, each read from Room for this request."""
    lines, reports = {}, {}
    for core in cores or ():
        identity = _core(core)
        card = _card(room, identity)
        if card is None:
            continue
        if card.get('progress'):
            lines[identity] = card['progress']
        report_doc = card.get('reports')
        if isinstance(report_doc, dict) and report_doc.get('items'):
            reports[identity] = report_doc['items']
    return {'schemaVersion': SCHEMA_VERSION, 'as_of': time.time(), 'progress': lines, 'reports': reports}
