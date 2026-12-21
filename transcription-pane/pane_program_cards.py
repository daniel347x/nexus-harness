"""The App's live Program Core card reads, built straight from Room for each request.

There is no builder, publication, revision, cache or second grouping rule here: every call reads
Room's own program, card, report and mark rows for that request, and any failed read raises
``CardReadError`` by name. A fact Room does not record (a seal's kind or outcome, a reopened core,
the retired seal queue) answers ``None``; it is never reconstructed from history.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import sys
import time

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import program_cards
from engine.room import Room
from engine.state import StateRefused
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
    """An honest absent row answers None; every other failure or malformed envelope is named."""
    if (
        isinstance(answer, Mapping)
        and answer.get('ok') is True
        and answer.get('error') is None
        and isinstance(answer.get('data'), Mapping)
    ):
        return answer['data']
    if isinstance(answer, Mapping) and answer.get('ok') is False:
        err = answer.get('error')
        if isinstance(err, Mapping) and err.get('code') == 'not_found':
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


def _card(room: Room, core: str, *, program=program_cards._UNSET):
    """One program's card via the shared Room loader on the caller's borrowed request Room, or None when absent."""
    try:
        return program_cards.ProgramCards().load(f'[ap:{core}]', room=room, program=program)
    except StateRefused as err:
        raise CardReadError(
            f'card({core})',
            {'ok': False, 'error': {'code': err.code, 'message': err.message}},
        ) from err
    except ValueError as err:
        raise CardReadError(
            f'card({core})',
            {'ok': False, 'error': {'code': 'malformed_room_answer', 'message': str(err)}},
        ) from err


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
            'card': card}


def _hub_seals(programs: dict[str, dict]) -> dict:
    """Sealed programs from Room's recorded rows; reopened, seal kind/outcome and the queue are not recorded."""
    sealed = {core: {'sealed_at': row.get('sealed_at'), 'sealed_by': row.get('sealed_by')}
              for core, row in programs.items() if row.get('lifecycle') == 'sealed'}
    return {'sealed': sealed, 'reopened': None, 'queue': None, 'scan_as_of': None}


# @beacon[
#   id=opc-pane@pane_program_cards.seal_block,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The program-seal answer's seal facts read from Room's sealed program rows selected by lifecycle='sealed' and include_sealed=True at the request: sealed cores with sealed_at and sealed_by, the recorded facts. A seal kind/outcome, a reopened core and the retired seal queue are not recorded by Room and answer None; a failed Room read raises CardReadError with the core's error code, never an empty seal set.,
# ]
def seal_block(room: Room) -> dict:
    """Sealed programs from Room; facts Room does not record answer None, never a guess."""
    rows, _ = drain_programs(room, lifecycle="sealed", include_sealed=True)
    return _hub_seals({_core(row['id']): row for row in rows})


# @beacon[
#   id=opc-pane@pane_program_cards.snapshot,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The V1 card page built live for one request: starred programs in star order from Room.marks joined to Room.programs(mark='star', include_sealed=True) and the sealed inventory from Room.programs(lifecycle='sealed', include_sealed=True) merged by core, delegated through ProgramCards.load(..., room=room, program=row) on the caller's borrowed request Room (full Owed and 10 visible Reports plus earlier count with briefs; identical display_card projection when row is None for a stale star; StateRefused and ValueError mapped to CardReadError), plus the seal block from the merged rows. Zero publication, revision, positions, migration gate or private grouping rule; a stale star with no recorded program or card is skipped; no unstarred open program body is projected.,
# ]
def snapshot(room: Room) -> dict:
    """Every starred program the card page can show, built from Room for this request."""
    starred_rows, _ = drain_programs(room, mark="star", include_sealed=True)
    sealed_rows, _ = drain_programs(room, lifecycle="sealed", include_sealed=True)
    by_core = {_core(row['id']): row for row in (*starred_rows, *sealed_rows)}
    programs, cores = {}, []
    for star in _starred(room):
        core = _star_core(star['subject'])
        if core in programs:
            continue
        row = by_core.get(core)
        card = _card(room, core, program=row)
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
    card = _card(room, identity, program=row)
    starred = bool(drain_marks(room, "star", subject=f"program:[ap:{identity}]")[0])
    return _entry(identity, row, card, starred=starred)


# @beacon[
#   id=opc-pane@pane_program_cards.progress,
#   slice_labels=opc-cards-reports,opc-programs,opc-pane,
#   kind=ast,
#   comment=The listed programs' progress and report items delegated through _card(room, identity) to ProgramCards.load(..., room=room) with omitted program (_UNSET, never synthetic program=None) so ProgramCards.load reads Room.program(handle, live=False) by PK on the caller's borrowed request Room before display_card projection (program_row_present truthful for both live programs and true orphans; full Reports with 10 visible plus earlier count and briefs; StateRefused and ValueError mapped to CardReadError; absent card adds no line, zero second Store or cache).,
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
