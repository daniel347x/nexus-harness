"""☆ item favorites: one record per starred message or tool call, held in the engine store.

Every active star is `mark_marks(kind='star')` under the canonical `turn:<prefixed sid>@<message>[/<call>]`
subject, and the saved copy Dan reads back is `mark_notes(subject_kind='turn')`'s `captured` bytes with their
`captured_sha256`; its note and parts are the same row and the same `mark_note_parts`. Unstar clears the star and
retains the row, so the saved copy and the note survive; there is no `item-favorites/` folder, `bodies/` file or
C8 recovery file.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

import item_keys
import item_reader
import mark_document
import note_saves

SCHEMA = 1
NOTE_LIMIT = note_saves.NOTE_LIMIT
EXCERPT = 200
LABEL_FIELDS = {'title': 400, 'role': 40, 'program': 6, 'managerSession': 80}


class CaptureError(Exception):
    """A star that could not be saved: the page rolls its ★ back and says why."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status = code, status


def _label(value):
    """Display hints only (title, role, program core, Manager-Session): strings within bounds, anything else dropped."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, limit in LABEL_FIELDS.items():
        text = value.get(name)
        if isinstance(text, str) and text.strip() and len(text) <= limit and text.isprintable():
            if name != 'program' or re.fullmatch(r'[A-Z0-9]{6}', text):
                out[name] = text
    return out


# @beacon[
#   id=opc-pane@locate_item,
#   slice_labels=opc-pane,opc-marks,
#   kind=ast,
#   comment=Thin delegate: item_reader.locate_item owns the scan. This keeps the Show resolver's one-reader shape (seq, fileEpoch, complete).,
# ]
def locate_item(key, backend, address, read_page):
    """One destination reader's location, adapted from item_reader. No scan of its own."""
    hit = item_reader.locate_item(key, read_page, [(backend, address)])[0]
    return {'seq': hit['seq'], 'fileEpoch': hit['fileEpoch'], 'complete': hit['complete']}


# @beacon[
#   id=opc-pane@live_snapshot,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Thin delegate: a History tool row's whole call comes from item_reader.read_item on the live reader, located by key. None when that reader does not hold the call; a star never takes a neighbour.,
# ]
def live_snapshot(key, backend, address, read_page, read_snapshot):
    """One call's whole record from its live reader; None when that reader does not hold it."""
    try:
        item = item_reader.read_item(key, read_page, candidates=[(backend, address)], read_snapshot=read_snapshot)
    except item_reader.ItemReadError:
        return None
    return item.get('snapshot')


# @beacon[
#   id=opc-pane@capture_item,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Thin adapter over item_reader.read_item: shapes the entry and body (message parts joined, a call's snapshot, oversize and preview labels unchanged). The ref is a hint. A key no reader holds fails the star; a neighbour is never saved.,
# ]
def capture_item(key, ref, read_page, read_snapshot, *, label=None, clock=time.time, candidates=None):
    """(entry fields, body) for one item. The span and any relocation belong to item_reader."""
    session, message, _call_id = item_keys.parse(key)
    try:
        item = item_reader.read_item(key, read_page, hint=ref, candidates=candidates, read_snapshot=read_snapshot)
    except item_reader.ItemReadError as error:
        raise CaptureError(error.code, error.status, str(error)) from error
    now = clock()
    source = item['source']
    common = {'session': session, 'backend': source['backend'], 'seq': source['seq'], 'label': _label(label),
              'completeness': item['completeness']}
    if item['kind'] == 'message':
        body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'message', 'role': item.get('role'),
                'text': item['text'], 'textBytes': item.get('textBytes') or 0, 'parts': item.get('parts'),
                'time': item.get('time'), 'model': item.get('model'), 'effort': item.get('effort'),
                'savedAt': now, 'completeness': item['completeness'],
                'source': {'backend': source['backend'], 'session': session, 'seq': source['seq']}}
        fields = {'kind': 'message', 'role': item.get('role'), 'time': item.get('time'),
                  'excerpt': item['text'][:EXCERPT], 'availability': item['availability'], **common}
        return fields, body
    call = item.get('call') or {}
    body = {'schemaVersion': SCHEMA, 'key': key, 'kind': 'call', **(item.get('callFacts') or {}), 'message': message,
            'savedAt': now, 'completeness': item['completeness'],
            'source': {'backend': source['backend'], 'session': session, 'seq': source['seq']}}
    body.update(item.get('snapshotFields') or {})
    excerpt = body.get('input') if isinstance(body.get('input'), str) else ''
    fields = {'kind': 'call', 'role': 'assistant', 'tool': call.get('name'), 'status': body.get('status'),
              'time': call.get('time'), 'excerpt': excerpt[:EXCERPT], 'availability': item['availability'], **common}
    return fields, body


# @beacon[
#   id=opc-pane@ItemStars,
#   slice_labels=opc-pane,opc-data-map,
#   kind=ast,
#   comment=The one ☆ store over the engine's mark tables: stars are mark_marks(kind='star') on canonical turn subjects and the saved copy is mark_notes('turn').captured with its sha256, so body() verifies the exact captured bytes and never reads a bodies/ file; only turn: subjects are indexed, so program and session stars never appear in the item list. Star is idempotent, unstar retains the row whole, and re-star either restores a retained row inside the batch (captured body and note untouched) or captures once; a note save is one C8 mark transaction. Active stars and noted retained entries page on the store's own revision.,
# ]
class ItemStars:
    """☆ stars over the one engine store: mark_marks('star') + mark_notes('turn', captured=…)."""

    def __init__(self, folder=None, lock_path=None, clock=time.time):
        self.folder = folder      # accepted from callers that still pass the old Library folder; never read
        self.lock_path = lock_path
        self.clock = clock

    # ---- addresses

    @staticmethod
    def _subject(key):
        from engine.mark.addresses import to_canonical
        item_keys.parse(key)
        return to_canonical(key)

    @staticmethod
    def _note_id(key):
        """A turn note's subject id: `<prefixed sid>@<message>[/<call>]`."""
        item_keys.parse(key)
        return key[len('item:'):].partition(':')[2]

    @staticmethod
    def _entry(row, note):
        entry = dict(row.meta)
        entry['pinned_at'] = row.set_at
        if note is not None and note.text:
            entry['note'] = note.text
            entry['noted'] = note.noted_at or note.updated_at
        return entry

    @staticmethod
    def _revision(marks):
        """The list's own monotonic revision: a star write or a turn-note write moves it."""
        return f"{marks.revision('item-favorites')}.{marks.revision('turn')}"

    def _index(self, marks):
        """(active entries, retained entries) keyed by wire item key, notes included; only turn subjects."""
        notes = {row.subject_id: row for row in marks.list_notes('turn', include_captured=False)}
        active, retained = {}, {}
        for row in marks.list_marks('star', subject_range=('turn:', 'turn;'), include_cleared=True):
            key = _wire(row.subject)
            entry = self._entry(row, notes.get(row.subject[len('turn:'):]))
            if row.cleared_at is None:
                active[key] = entry
            else:
                retained[key] = entry
        return active, retained

    def _snapshot(self, marks):
        revision = self._revision(marks)
        active, retained = self._index(marks)
        notes = {key: entry['note'] for key, entry in retained.items() if entry.get('note')}
        noted = {key: entry for key, entry in retained.items() if entry.get('note')}
        return revision, active, notes, noted

    # ---- reading

    def revision(self):
        """The list's change witness (stars and turn notes together); '0.0' before anything is written."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return self._revision(marks)

    def snapshot(self, *, uncached=False):
        """(revision, active stars, retained notes, retained noted entries) from one fresh read."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return self._snapshot(marks)

    def page(self, *, rev=None, after=None, limit=200, uncached=False):
        """One revisioned slice: active stars first, then noted retained entries. None for the entry maps
        means unchanged; `next_after` names the last key while more remain."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            revision = self._revision(marks)
            if not uncached and after is None and rev is not None and rev == revision:
                return revision, None, None, None, None
            active, retained = self._index(marks)
            keys = list(active) + [key for key, entry in retained.items() if entry.get('note')]
            start = keys.index(after) + 1 if (after is not None and after in keys) else 0
            selected = keys[start:start + min(200, limit)]
            stars = {key: active[key] for key in selected if key in active}
            noted = {key: retained[key] for key in selected if key in retained and retained[key].get('note')}
            next_after = selected[-1] if selected and start + len(selected) < len(keys) else None
        return revision, stars, {key: entry['note'] for key, entry in noted.items()}, noted, next_after

    def all(self):
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return self._index(marks)[0]

    def retained_notes(self):
        """{key: note} for the unstarred entries that carry a note, so a note outlives its star in the page."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return {key: entry['note'] for key, entry in self._index(marks)[1].items() if entry.get('note')}

    def retained_noted(self):
        """{key: entry} for the unstarred entries that carry a note, whole entries as `all()` answers active ones."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return {key: entry for key, entry in self._index(marks)[1].items() if entry.get('note')}

    def get(self, key):
        """(entry, 'active' | 'retained') or (None, None)."""
        subject = self._subject(key)
        note_id = self._note_id(key)
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            row = marks.get_mark(subject, 'star') or marks.get_mark(subject, 'star', include_cleared=True)
            note = marks.get_note('turn', note_id)
        if row is None:
            return None, None
        return self._entry(row, note), ('active' if row.cleared_at is None else 'retained')

    def body(self, key):
        """The exact captured copy of an active or retained star, checked against its recorded hash.

        None only when the key was never saved; a missing, hash-mismatched or unreadable capture is a 502.
        """
        subject = self._subject(key)
        note_id = self._note_id(key)
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            row = marks.get_mark(subject, 'star', include_cleared=True)
            note = marks.get_note('turn', note_id, include_deleted=True)
        if row is None:
            return None
        if note is None or note.captured is None:
            raise CaptureError(502, 'read-failure', 'saved copy unavailable: the saved copy was not captured')
        if (note.captured_sha256 is None
                or hashlib.sha256(note.captured.encode('utf-8')).hexdigest() != note.captured_sha256):
            raise CaptureError(502, 'read-failure', 'saved copy unavailable: it does not match its recorded hash')
        try:
            return json.loads(note.captured)
        except ValueError:
            raise CaptureError(502, 'read-failure', 'saved copy unavailable: the saved copy is not readable') from None

    # ---- writing

    def star(self, key, capture):
        """Star `key`: (entry, how) with how 'existing', 'restored' or 'captured'. `capture()` -> (fields, body)
        runs only for a key the store does not hold, outside the write transaction."""
        subject = self._subject(key)
        note_id = self._note_id(key)
        with mark_document.open_marks(self.clock) as marks:
            active = marks.get_mark(subject, 'star')
            if active is not None:
                return self._entry(active, marks.get_note('turn', note_id)), 'existing'
            retained = marks.get_mark(subject, 'star', include_cleared=True)
            if retained is not None:
                row = marks.set_mark(subject, 'star', preserve_set_at=True)
                return self._entry(row, marks.get_note('turn', note_id)), 'restored'
        fields, body_value = capture()
        raw = json.dumps(body_value, ensure_ascii=False, separators=(',', ':'))
        digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        saved = {}
        with mark_document.open_marks(self.clock) as marks:
            def commit(store):
                # A row another request wrote while this one captured is authoritative: a live star is
                # that exact entry, and a retained row is restored whole, never re-captured.
                existing_row = store.get_mark(subject, 'star', include_cleared=True)
                if existing_row is not None:
                    if existing_row.cleared_at is None:
                        saved['row'], saved['how'] = existing_row, 'existing'
                    else:
                        saved['row'], saved['how'] = store.set_mark(subject, 'star', preserve_set_at=True), 'restored'
                    saved['note'] = store.get_note('turn', note_id)
                    return
                saved['row'] = store.set_mark(subject, 'star', meta=dict(fields))
                saved['note'], _outcome = store.put_note('turn', note_id, text='', captured=raw,
                                                        captured_sha256=digest)
                saved['how'] = 'captured'
            marks.batch(commit)
        return self._entry(saved['row'], saved.get('note')), saved['how']

    def unstar(self, key, *, delete_note=False, snapshot=False):
        """Retain an active entry whole; optionally clear note/parts in this same change (also on a retained
        entry). Ordinary unstar keeps the note exactly; the captured copy is never removed."""
        subject = self._subject(key)
        note_id = self._note_id(key)
        with mark_document.open_marks(self.clock) as marks:
            active = marks.get_mark(subject, 'star')
            retained = None if active is not None else marks.get_mark(subject, 'star', include_cleared=True)
            changed = False
            if active is not None:
                marks.clear_mark(subject, 'star', retain=True)
                changed = True
            elif retained is None:
                return False
            result = None
            if delete_note:
                note = marks.get_note('turn', note_id, include_deleted=True)
                if note is not None and note.text:
                    marks.delete_note('turn', note_id)
                    result = {'outcome': 'applied', 'current': '', 'snapshotRevision': marks.revision('turn')}
                    changed = True
            if not snapshot:
                return changed
            revision, stars, notes, noted = self._snapshot(marks)
        reply = {'schemaVersion': 1, 'key': key, 'entry': None, 'revision': revision,
                 'stars': stars, 'retainedNotes': notes, 'retainedNoted': noted}
        return note_saves.attach(reply, ({key: result} if result is not None else {}), revision)

    def note(self, key, note):
        """Compatible legacy delegate: normalized {note}, False for a key never saved; all saves use C8."""
        try:
            self.save_note(key, {'note': note})
        except CaptureError as error:
            if error.code == 404:
                return False
            raise
        return True

    def _note_reply(self, marks, key, row, note, outcome):
        revision, stars, notes, noted = self._snapshot(marks)
        reply = {'schemaVersion': 1, 'key': key, 'entry': self._entry(row, note), 'revision': revision,
                 'stars': stars, 'retainedNotes': notes, 'retainedNoted': noted}
        return note_saves.attach(reply, {key: note_saves.map_outcome(outcome)}, revision)

    def save_note(self, key, payload):
        """Field-only or legacy note save on the active or retained entry; changes only note/noted."""
        subject = self._subject(key)
        note_id = self._note_id(key)
        request = note_saves.request('item', key, payload, normalize=note_saves.normalized)
        with mark_document.open_marks(self.clock) as marks:
            row = marks.get_mark(subject, 'star', include_cleared=True)
            if row is None:
                raise CaptureError(404, 'missing', 'that item was never starred')
            note, outcome = marks.put_note('turn', note_id, text=request.text, parts=request.parts,
                                           base=None if request.base is note_saves.MISSING else request.base,
                                           operation_id=request.operationId, retry=request.retry)
            return self._note_reply(marks, key, row, note, outcome)

    def note_versions(self, key):
        """This item's exact C8 versions from mark_history; no recovery folder."""
        note_id = self._note_id(key)
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return marks.note_versions('turn', note_id)


def _wire(subject):
    from engine.mark.addresses import to_wire
    return to_wire(subject)
