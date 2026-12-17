"""One note per session, held in the engine's mark tables so a note outlives its star.

SessionNotes writes `mark_notes(subject_kind='session')` through MarkStore and never touches
`SessionPins.set`/`_write`, never creates a `kind='star'` row, and keeps no Library note file or
`app-marks/recovery/` folder: exact versions are `mark_history`. Every read is one request-scoped `MarkStore`
read and every save one mark transaction.
"""
from __future__ import annotations

import time

import mark_document
import note_saves
from oc_pins import SessionPins

NOTE_LIMIT = note_saves.NOTE_LIMIT


# @beacon[
#   id=opc-pane@SessionNotes,
#   slice_labels=opc-pane,opc-history,
#   kind=ast,
#   comment=Independent session notes held in the engine store as mark_notes(subject_kind='session') with versioned history in mark_history: first pinned_at stays, noted moves only with the text, an empty note leaves no entry, _native parses both engine-free and engine-prefixed wire keys via engine.mark.addresses, and set_note returns the saved entry by normalized wire key. Every read and the revisioned snapshot open one request-scoped MarkStore.reader() read of the store's own session notes and its revision counter, saves write through one MarkStore.open() mark transaction, and no Library notes file or recovery folder is touched.,
# ]
class SessionNotes:
    """{schemaVersion: 1, notes: {session:KEY: {pinned_at, note, noted}}}; no note, no entry."""

    kind = 'session-notes'
    rev_kind = 'session'

    def __init__(self, path=None, lock_path=None, clock=time.time):
        self.path = path          # accepted from callers that still pass a Library path; never read
        self.lock_path = lock_path
        self.clock = clock

    @staticmethod
    def _check_key(key):
        SessionPins._check_key(key)
        if not key.startswith('session:'):
            raise ValueError('a session:<session key> note key is required')

    @classmethod
    def _native(cls, key):
        """The canonical prefixed session id a wire session key names (cc-…, agy-…, ses_…)."""
        cls._check_key(key)
        from engine.mark.addresses import MarkAddressKind, parse_mark_address, to_canonical
        return parse_mark_address(to_canonical(key), allowed_kinds=(MarkAddressKind.SESSION,)).session_id

    @staticmethod
    def _entry(row):
        return {'pinned_at': row.created_at, 'note': row.text, 'noted': row.noted_at or row.updated_at}

    def _entries(self, marks):
        from engine.mark.addresses import to_wire
        return {to_wire(row.subject): self._entry(row) for row in marks.list_notes('session', include_captured=False) if row.text}

    def get(self, key):
        native = self._native(key)
        with mark_document.read_marks() as marks:
            row = marks.get_note('session', native, include_captured=False)
        return self._entry(row) if row is not None and row.text else None

    def all(self):
        with mark_document.read_marks() as marks:
            return self._entries(marks)

    def snapshot(self):
        """Entries and the store's own session revision, both from one request-scoped read."""
        with mark_document.read_marks() as marks:
            return {'pins': self._entries(marks), 'revision': marks.revision(self.rev_kind)}

    def set_note(self, key, text):
        """Legacy delegate retaining normalization and the entry-or-None return, through the common C8 saver."""
        from engine.mark.addresses import to_canonical, to_wire
        self._check_key(key)
        wire = to_wire(to_canonical(key))
        return self.save_note(key, {'note': text})['notes'].get(wire)

    def save_note(self, key, payload):
        """Save only this session's note under the C8 rules in one mark transaction; ACK the snapshot."""
        native = self._native(key)
        request = note_saves.request('session', key, payload, normalize=note_saves.normalized)
        with mark_document.open_marks(self.clock) as marks:
            _row, outcome = marks.put_note('session', native, text=request.text, parts=request.parts,
                                           base=None if request.base is note_saves.MISSING else request.base,
                                           operation_id=request.operationId, retry=request.retry)
            reply = {'schemaVersion': 1, 'notes': self._entries(marks)}
            revision = marks.revision(self.rev_kind)
        return note_saves.attach(reply, {key: note_saves.map_outcome(outcome)}, revision)

    def note_versions(self, key):
        """This session's exact C8 versions from mark_history; no recovery files."""
        native = self._native(key)
        with mark_document.read_marks() as marks:
            return marks.note_versions('session', native)
