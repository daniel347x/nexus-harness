"""The live view's one unit rule, over each backend's own recorded evidence.

Evidence clocks are epoch milliseconds. Each row has a canonical session ``key`` (without the
``session:`` pin prefix), optional ``parent_key``/``program``, ``manager``, ``live`` and ``last_at``.
Membership (★/📌) and sealed cores are read from Room per request; this module never reads a backend,
Workflowy, a transcript, the archive, or keeps a publication of its own.
"""
from __future__ import annotations

from pathlib import Path
import sys

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_history_settings
from pane_room import drain_marks, drain_programs
from program_cards import core_of
from engine.room import Room


# @beacon[
#   id=opc-pane@session_key,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Formats a session key from an explicitly recorded engine and exact id, or preserves an already typed canonical key; never chooses an engine from an id prefix.,
# ]
def session_key(identity, *, engine=None):
    """Format an explicitly typed reference; an untyped id alone proves no engine."""
    if not isinstance(identity, str) or not identity:
        return None
    if ':' in identity:
        namespace, value = identity.split(':', 1)
        return identity if namespace in ('claude', 'opencode', 'antigravity') and value else None
    if engine not in ('claude', 'opencode', 'antigravity'):
        return None
    return engine + ':' + identity


def unit_keys(rows):
    """Attribute units once by source ancestry; Managers are always freestanding.

    A missing parent still names the root unit, so a child pin works before its
    parent arrives. Cycles use a stable root rather than dropping any session.
    Program attribution itself belongs to list_program/opencode_row, not here.
    """
    by_key = {row['key']: row for row in rows}
    assigned = {}
    for key in by_key:
        path, seen, current = [], set(), key
        while current not in assigned:
            if current in seen:
                unit = 'session:' + min(path[path.index(current):])
                break
            seen.add(current)
            path.append(current)
            row = by_key.get(current, {})
            if row.get('manager'):
                unit = 'session:' + current
                break
            if row.get('program'):
                unit = 'program:' + row['program']
                break
            parent = row.get('parent_key')
            if not parent:
                unit = 'session:' + current
                break
            current = parent
        else:
            unit = assigned[current]
        for child in path:
            assigned[child] = unit
    return assigned


# @beacon[
#   id=opc-pane@universe,
#   slice_labels=opc-pane,opc-history,opc-programs,
#   kind=ast,
#   comment=The ONE live-universe rule over independent millisecond evidence: whole source units enter by live/waiting, a session/program/subagent star or separate visual pin, or the selected activity window; all applies no rule and no cap. Slow-scan idle evidence is not read here, so a rule-(c) horizon can never stand in for a current fact.,
# ]
def universe(view, now_ms, claude_rows, opencode_rows, pins, *, settings=None, _units=None):
    """Return unit keys, not browser rows; no member of an admitted unit is split.

    ``live`` is supplied by each backend's existing liveness authority. Pins are membership
    keys read per request from Room's star and showcase marks. Their union affects only display
    inclusion, never either store's contents.
    """
    settings = settings if settings is not None else oc_history_settings.load()
    rows = (*claude_rows, *opencode_rows)
    units = _units if _units is not None else unit_keys(rows)
    if view == 'all':
        return set(units.values())
    window = settings.view_wide_window_days if view == 'month' else settings.view_window_days
    cutoff = now_ms - window * 86_400_000
    pinned_units = set()
    for key in pins:
        if key.startswith('program:'):
            pinned_units.add(key)
        elif key.startswith('session:'):
            session = key[len('session:'):]
            # Native subagents share their parent conversation's unit even when
            # discovery has not run (and never trigger a transcript walk here).
            parent = session.split('/agent-', 1)[0]
            pinned_units.add(units.get(session, units.get(parent, 'session:' + parent)))
    selected = set()
    for row in rows:
        unit = units[row['key']]
        if row.get('live') or unit in pinned_units or row.get('last_at', 0) >= cutoff:
            selected.add(unit)
    return selected


def membership(room: Room) -> dict[str, None]:
    """Keys that keep a whole display unit available: Room's active ★ and 📌 program/session mark subjects."""
    subjects = {
        row['subject']
        for kind in ('star', 'showcase')
        for prefix in ('program:', 'session:')
        for row in drain_marks(room, kind, subject_prefix=prefix)[0]
    }
    return dict.fromkeys(key for key in subjects if key.startswith(('program:', 'session:')))


def sealed_cores(room: Room) -> set[str]:
    """Program cores Room records as sealed now, read from the sealed program rows themselves."""
    rows, _ = drain_programs(room, lifecycle='sealed', include_sealed=True)
    return {core_of(row['id']) for row in rows if row.get('lifecycle') == 'sealed'}


# @beacon[
#   id=opc-pane@universe.project,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Project the existing whole-unit display rule for one request: membership from Room's active star and showcase marks and sealed cores from Room's program rows, with unit_keys computed once per call so an old done pin remains available in Pinned outside the view's age window. Reads only; never changes favorites, cards, lifecycle or program records.,
# ]
def project(room: Room, view, now_ms, *, claude_rows, opencode_rows, settings=None):
    """Display inclusion and attribution for one request; separate visual pins never become stars."""
    cc, oc = tuple(claude_rows), tuple(opencode_rows)
    units = unit_keys((*cc, *oc))
    selected = universe(view, now_ms, cc, oc, membership(room), settings=settings, _units=units)
    return selected, units
