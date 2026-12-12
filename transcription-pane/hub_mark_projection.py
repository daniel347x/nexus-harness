"""Pure RAM projections from one engine mark-store snapshot into the AppRoomHub's mark snapshots.

The Hub opens ONE read snapshot per lap and hands this module its raw rows; nothing here opens a Store, a
connection, a lock or a cache. Row maps are ``dataclasses.asdict`` rows indexed exactly as the Hub reads them:

* ``mark_rows``: ``(subject, kind, value)`` -> mark row (cleared rows included; every kind filters the way its
  store does);
* ``note_rows``: ``(subject_kind, subject_id)`` -> note row;
* ``view_rows``: ``view_id`` -> view row (saved and recent state on the same row);
* ``tag_rows``: ``tag_id`` -> tag definition row;
* ``meta``: ``mark_meta`` key -> value;
* ``revisions``: the route counters the Hub patches, keyed ``(route, shard | None)`` in memory (a cold lap passes
  the map empty and the store's own ``rev:<kind>`` mark_meta counter is the fallback).

``project_marks`` answers ``{kind: {'revision', 'entries', 'data'}}`` for every existing ``marks.KINDS`` entry
plus ``session-names``. ``entries`` is the exact wire document each adapter serves; ``data`` carries the extra
RAM a list/page/point read needs (retained stars, the recent-root cards, per-session round-read shards, the
native-keyed name rows). The Hub wraps each answer in its frozen ``MarkKindSnapshot``; adapters thaw through
:func:`thaw` before answering a route, so a frozen snapshot is never handed to a caller that mutates JSON.

The tag-cohort contract lives here: a ``mark.changed`` for a tag assignment names ``tag:<subject>`` and cannot
identify one ``(subject, kind, value)`` row, so the item-tags projection always rebuilds the whole cohort from
the snapshot instead of patching one assignment from an event.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import sys

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.mark.addresses import to_wire  # noqa: E402  (the one canonical/wire codec)

# ---------------------------------------------------------------- the Hub singleton and its frozen snapshot

def hub():
    """The one process ``AppRoomHub``; the import is lazy so this module loads before app_room_hub.py exists."""
    from app_room_hub import get_hub
    return get_hub()


def ready_snapshot():
    """The current HubSnapshot; a non-ready snapshot becomes the Hub's own unavailable error (never empty data)."""
    return hub().require_ready()


def mark_kind(kind):
    """One ``MarkKindSnapshot`` from the ready Hub snapshot, failing closed until the mark import has run."""
    snapshot = ready_snapshot()
    if not snapshot.marks_migrated:
        from engine.mark.addresses import MarkMigrationPendingError
        raise MarkMigrationPendingError('mark migration pending; run oc.sh room mark import-legacy')
    return snapshot.marks[kind]


def mark_snapshot(kind):
    """(revision, entries, data) for one kind, thawed out of the frozen Hub snapshot for a route answer."""
    shot = mark_kind(kind)
    return shot.revision, thaw(shot.entries), thaw(shot.data)


def thaw(value):
    """A plain, mutable copy of a frozen snapshot value (Mapping -> dict, sequence -> list)."""
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [thaw(item) for item in value]
    return value


# ---------------------------------------------------------------- the pure projection

# @beacon[
#   id=opc-pane@project_marks,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Pure projection of one Hub read snapshot's raw mark rows into the frozen RAM document of every marks kind plus session-names; no Store, lock or cache is touched. Entries keep each store's exact wire shape, retention, ordering and shard split, and data carries the retired list/page reads (retained stars, recent-root cards, item-favorite active/retained maps, per-session round-read shards, native-keyed name rows).,
# ]
def project_marks(mark_rows, note_rows, view_rows, tag_rows, meta, revisions):
    """Map one snapshot's raw rows into ``{kind: {revision, entries, data}}`` for every route kind."""
    mark_rows = dict(mark_rows or ())
    note_rows = dict(note_rows or ())
    view_rows = dict(view_rows or ())
    tag_rows = dict(tag_rows or ())
    meta = dict(meta or ())
    revisions = dict(revisions or ())
    return {
        'stars': _stars(mark_rows, revisions, meta),
        'showcase': _simple(mark_rows, 'showcase', revisions, 'showcase', meta),
        'bookmarks': _simple(mark_rows, 'bookmark', revisions, 'bookmarks', meta),
        'session-notes': _session_notes(note_rows, revisions, meta),
        'session-names': _session_names(mark_rows, revisions, meta),
        'item-tags': _item_tags(mark_rows, tag_rows, revisions, meta),
        'view-saved': _view_saved(note_rows, view_rows, revisions, meta),
        'model-choices': _model_choices(mark_rows, revisions, meta),
        'view-roots': _view_roots(note_rows, view_rows, meta, revisions),
        'item-favorites': _item_favorites(mark_rows, note_rows, revisions, meta),
        'round-reads': _round_reads(mark_rows, meta, revisions),
    }


# ---------------------------------------------------------------- row access in SQL order

def _revision_of(revisions, name, shard=None, *, meta=None):
    """One route counter: the Hub's event-counter map first, then the mark_meta counter, then '0'.

    The Hub keeps its route revisions in memory keyed ``(route, shard | None)`` and patches only the routes an
    event touched; a cold lap passes the map empty, so the store's own ``rev:<route>`` counter (read from the same
    snapshot's mark_meta) is the fallback — the revision a client last saw is never answered stale."""
    for alias in _REVISION_ALIASES.get(name, (name,)):
        keys = ((alias, shard), f'rev:{alias}:{shard}', f'{alias}:{shard}') if shard is not None \
            else ((alias, None), f'rev:{alias}', alias)
        for key in keys:
            if key in revisions:
                return str(revisions[key])
    if meta is not None:
        keys = (f'rev:{name}:{shard}',) if shard is not None else (f'rev:{name}',)
        for alias in _REVISION_ALIASES.get(name, (name,)):
            for key in keys:
                alias_key = key.replace(f'rev:{name}', f'rev:{alias}', 1)
                if alias_key in meta:
                    return str(meta[alias_key])
    return '0'


# Route revisions the Hub patches and the mark_meta counters each store bumps are spelled differently.
_REVISION_ALIASES = {
    'session': ('session', 'session-notes'),
    'session-notes': ('session-notes', 'session'),
    'view_recent': ('view_recent', 'view-roots'),
    'view-roots': ('view-roots', 'view_recent'),
    'view_saved': ('view_saved', 'view-saved'),
    'view-saved': ('view-saved', 'view_saved'),
    'round-reads': ('round-reads', 'round-reads-since'),
    'turn': ('turn', 'item-favorites'),
}


def _marks(mark_rows, kind, *, include_cleared=False, subject_range=None):
    """Live (or all) rows of one kind, ordered exactly as ``MarkStore.list_marks`` answers (subject, kind, value)."""
    rows = [row for (subject, row_kind, _value), row in mark_rows.items()
            if row_kind == kind and (include_cleared or row.get('cleared_at') is None)
            and (subject_range is None or subject_range[0] <= subject < subject_range[1])]
    rows.sort(key=lambda row: (row['subject'], row['kind'], row['value']))
    return rows


def _notes(note_rows, subject_kind, *, include_deleted=False):
    """Rows of one note kind in ``list_notes`` order (updated_at DESC, id ASC), live only unless deleted wanted."""
    rows = [row for (kind, _subject_id), row in note_rows.items()
            if kind == subject_kind and (include_deleted or row.get('state') == 'live')]
    rows.sort(key=lambda row: (-float(row.get('updated_at') or 0.0), int(row.get('id') or 0)))
    return rows


def _views_in_order(views, field):
    """Rows ordered by a timestamp descending with SQLite's NULLs-last rule, then view_id."""
    rows = list(views)
    rows.sort(key=lambda row: (row.get(field) is None, -(row.get(field) or 0.0), str(row.get('view_id') or '')))
    return rows


def _since(meta):
    """The round-reads baseline as float seconds, or None, from the raw meta text."""
    value = meta.get('round_reads_since')
    try:
        return float(value) if value not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _model_value(meta):
    """The wire entry one ``kind='model'`` row answers (MarkDocument._model_value, kept in step)."""
    value = {'pinned': bool(meta.get('pinned'))}
    if meta.get('used_at') is not None:
        value['usedAt'] = meta['used_at']
    if meta.get('variant'):
        value['variant'] = meta['variant']
    return value


# ---------------------------------------------------------------- each route kind's document

def _stars(mark_rows, revisions, meta):
    """Active program/session ★ entries (with an active Keep) and the retained program entries beside them."""
    kept = {row['subject'] for row in _marks(mark_rows, 'keep')}
    entries = {}
    for row in _marks(mark_rows, 'star'):
        subject = row['subject']
        if not subject.startswith(('program:', 'session:')):
            continue
        entry = {'pinned_at': row['set_at']}
        if subject in kept:
            entry['mark'] = 'keep'
        entries[to_wire(subject)] = entry
    retained = {}
    for row in _marks(mark_rows, 'star', include_cleared=True):
        if row.get('cleared_at') is None or not row['subject'].startswith('program:'):
            continue
        entry = {'pinned_at': row['set_at']}
        if (row.get('meta') or {}).get('retained_keep') is True:
            entry['mark'] = 'keep'
        retained[to_wire(row['subject'])] = entry
    return {'revision': _revision_of(revisions, 'stars', meta=meta), 'entries': entries,
            'data': {'retained': retained}}


def _simple(mark_rows, mark_kind, revisions, rev_name, meta):
    """A no-retention pin store's active entries: 📌 showcase or 🔖 bookmarks."""
    entries = {to_wire(row['subject']): {'pinned_at': row['set_at']}
               for row in _marks(mark_rows, mark_kind)}
    return {'revision': _revision_of(revisions, rev_name, meta=meta), 'entries': entries, 'data': {}}


def _session_notes(note_rows, revisions, meta):
    """One note per session; an empty note leaves no entry."""
    entries = {}
    for row in _notes(note_rows, 'session'):
        if not row.get('text'):
            continue
        entries[to_wire(row['subject'])] = {'pinned_at': row['created_at'], 'note': row['text'],
                                            'noted': row.get('noted_at') or row.get('updated_at')}
    return {'revision': _revision_of(revisions, 'session', meta=meta), 'entries': entries, 'data': {}}


def _native_key(subject):
    """The bare reader key one stored ``session:`` subject answers by (cc-/agy- prefixes drop, ses_ stays)."""
    sid = subject[len('session:'):] if subject.startswith('session:') else subject
    if sid.startswith('cc-'):
        return sid[3:]
    if sid.startswith('agy-'):
        return sid[4:]
    return sid


def _session_names(mark_rows, revisions, meta):
    """Display names by native key plus the subject-keyed rows get()/manager_session() resolve by precedence."""
    by_subject = {}
    for row in _marks(mark_rows, 'name'):
        stamp = (row.get('meta') or {}).get('manager_session')
        by_subject[row['subject']] = {'value': row.get('value') or '',
                                      'manager_session': str(stamp) if stamp else None}
    entries = {_native_key(subject): info['value'] for subject, info in by_subject.items() if info['value']}
    return {'revision': _revision_of(revisions, 'session-names', meta=meta), 'entries': entries,
            'data': {'by_subject': by_subject}}


def _item_tags(mark_rows, tag_rows, revisions, meta):
    """Tag definitions keyed ``tag:<id>`` plus the ``tags`` list every subject carrying assignments answers."""
    entries = {}
    for tag_id in sorted(tag_rows):
        definition = tag_rows[tag_id]
        if definition.get('cleared_at') is not None:
            continue
        entries['tag:' + tag_id] = {'name': definition['name'], 'color': definition['color'],
                                    'created': definition['created_at']}
    for row in _marks(mark_rows, 'tag'):
        entries.setdefault(to_wire(row['subject']), {'tags': []})['tags'].append(row['value'])
    return {'revision': _revision_of(revisions, 'item-tags', meta=meta), 'entries': entries, 'data': {}}


def _view_saved(note_rows, view_rows, revisions, meta):
    """Saved views (saved=1, saved_at DESC) and each one's own live ``view_saved`` note."""
    notes = {row['subject_id']: row for row in _notes(note_rows, 'view_saved')}
    saved = _views_in_order((row for row in view_rows.values() if row.get('saved')), 'saved_at')
    entries = {}
    for view in saved:
        note = notes.get(view['view_id'])
        live = note is not None and note.get('state') == 'live'
        entries['view:' + view['view_id']] = {
            'view_id': view['view_id'], 'viewId': view['view_id'],
            'root_kind': view['root_kind'], 'root_ref': view['root_ref'],
            'rootKind': view['root_kind'], 'rootRef': view['root_ref'],
            'renderSpec': view['render_spec'], 'rootTitle': view['root_title'],
            'rootDescription': view['root_description'],
            'saved': view['saved_at'], 'visited': view['last_opened_at'], 'device': view['saved_device'],
            'note': note['text'] if live else '',
            **({'noted': note['noted_at']} if live and note.get('noted_at') else {}),
        }
    return {'revision': f"{_revision_of(revisions, 'view-saved', meta=meta)}"
                         f".{_revision_of(revisions, 'view_saved', meta=meta)}",
            'entries': entries, 'data': {}}


def _model_choices(mark_rows, revisions, meta):
    """OpenCode model choices keyed ``model:<provider>/<model>``; the adapter applies its own read filter."""
    entries = {row['subject']: _model_value(row.get('meta') or {})
               for row in _marks(mark_rows, 'model')}
    return {'revision': _revision_of(revisions, 'model-choices', meta=meta), 'entries': entries, 'data': {}}


# The recent-roots page's constants and card shape are mirrored from view_roots (kept in step there); the Hub's
# cold projection must not import a pane adapter that itself calls the Hub.
_LIMITS = (10, 20, 30, 50, 100)
_DEFAULT_LIMIT = 30
_NOTED_MAX = None


def _view_card(view, note):
    """One recent-root card, byte-for-byte the shape `view_roots.ViewRoots._card` answers."""
    live = note is not None and note.get('state') == 'live'
    return {'key': view['view_id'], 'view_id': view['view_id'], 'viewId': view['view_id'],
            'root_kind': view['root_kind'], 'root_ref': view['root_ref'],
            'rootKind': view['root_kind'], 'rootRef': view['root_ref'],
            'renderSpec': view['render_spec'], 'rootTitle': view['root_title'],
            'rootDescription': view['root_description'],
            'root': {'id': 1, 'root': True, 'kind': view['root_kind'],
                     'how': view['root_kind'] if view['root_kind'] in ('node', 'subtree', 'dock') else 'node',
                     'handle': view['root_ref'], 'name': view['root_title'],
                     'description': view['root_description']},
            'count': 1, 'cursor': 0, 'note': note['text'] if live else '',
            'device': view['last_device'], 'created': view['created_at'],
            'visited': view['last_opened_at'], 'saved': view['saved_at']}


def _view_roots(note_rows, view_rows, meta, revisions):
    """Recent roots, most recently used first, at most the limit plus every older root carrying a note."""
    notes = {row['subject_id']: row for row in _notes(note_rows, 'view_recent')}
    raw_limit = meta.get('view_roots_limit', str(_DEFAULT_LIMIT))
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        limit = _DEFAULT_LIMIT
    if limit not in _LIMITS:
        limit = _DEFAULT_LIMIT
    recent = _views_in_order((row for row in view_rows.values()
                              if row.get('cleared_at') is None and row.get('last_opened_at') is not None),
                             'last_opened_at')
    kept = recent[:limit] + [view for view in recent[limit:] if view['view_id'] in notes]
    cards = [_view_card(view, notes.get(view['view_id'])) for view in kept]
    entries = {'view:' + card['key']: {key: value for key, value in card.items() if key != 'key'}
               for card in cards}
    return {'revision': f"{_revision_of(revisions, 'view-roots', meta=meta)}"
                         f".{_revision_of(revisions, 'view_recent', meta=meta)}.{limit}",
            'entries': entries,
            'data': {'limit': limit, 'limits': list(_LIMITS), 'notedMax': _NOTED_MAX, 'roots': cards}}


def _item_favorites(mark_rows, note_rows, revisions, meta):
    """Active turn stars and noted retained ones, with their live turn-note text, in the item list's own order."""
    notes = {row['subject_id']: row for row in _notes(note_rows, 'turn')}
    active, retained = {}, {}
    for row in _marks(mark_rows, 'star', include_cleared=True, subject_range=('turn:', 'turn;')):
        key = to_wire(row['subject'])
        note = notes.get(row['subject'][len('turn:'):])
        entry = dict(row.get('meta') or {})
        entry['pinned_at'] = row['set_at']
        if note is not None and note.get('text'):
            entry['note'] = note['text']
            entry['noted'] = note.get('noted_at') or note.get('updated_at')
        (active if row.get('cleared_at') is None else retained)[key] = entry
    notes_map = {key: entry['note'] for key, entry in retained.items() if entry.get('note')}
    noted = {key: entry for key, entry in retained.items() if entry.get('note')}
    entries = {key: {**entry, 'starred': True} for key, entry in active.items()}
    for key, entry in noted.items():
        entries.setdefault(key, {**entry, 'starred': False})
    return {'revision': f"{_revision_of(revisions, 'item-favorites', meta=meta)}"
                         f".{_revision_of(revisions, 'turn', meta=meta)}",
            'entries': entries,
            'data': {'active': active, 'retained': retained, 'notes': notes_map, 'noted': noted}}


def _round_reads(mark_rows, meta, revisions):
    """Explicit read marks split into one half-open session cohort each, with the baseline and shard counters."""
    import item_keys  # lazy: only the round-read shard split needs the item-key grammar
    readings = {}
    for row in _marks(mark_rows, 'read'):
        wire = to_wire(row['subject'])
        try:
            session = item_keys.parse(wire)[0]
        except ValueError:
            continue
        readings.setdefault(session, {})[wire] = {'read': row['value'] == '1', 'at': row['set_at']}
    shards = {}
    for key, value in revisions.items():
        if isinstance(key, tuple) and len(key) == 2 and key[0] == 'round-reads' and key[1] is not None:
            shards[str(key[1])] = str(value)
        elif isinstance(key, str) and key.startswith('rev:round-reads:'):
            shards[key[len('rev:round-reads:'):]] = str(value)
    for key, value in meta.items():
        # A cold lap has no in-memory overrides: the store's own per-session counters seed the shards (the
        # baseline counter 'rev:round-reads-since' is not a session shard).
        if isinstance(key, str) and key.startswith('rev:round-reads:') and key != 'rev:round-reads-since':
            shards.setdefault(key[len('rev:round-reads:'):], str(value))
    shards.update({session: shards.get(session, '0') for session in readings})
    baseline = _revision_of(revisions, 'round-reads', meta=meta)
    return {'revision': baseline,
            'entries': {wire: entry for session in readings.values() for wire, entry in session.items()},
            'data': {'since': _since(meta), 'reads': readings, 'revisions': shards,
                     'baseline_revision': baseline}}
