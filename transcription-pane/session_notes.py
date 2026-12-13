"""One note per session, held in the engine's mark tables so a note outlives its star.

SessionNotes writes `mark_notes(subject_kind='session')` through MarkStore and never touches
`SessionPins.set`/`_write`, never creates a `kind='star'` row, and keeps no Library note file or
`app-marks/recovery/` folder: exact versions are `mark_history`. Reads answer from the process `AppRoomHub`'s
RAM projection of the session-notes document.
"""
from __future__ import annotations

import time

import hub_mark_projection
import mark_document
import note_saves
from oc_pins import SessionPins

NOTE_LIMIT = note_saves.NOTE_LIMIT


# @beacon[
#   id=opc-pane@SessionNotes,
#   slice_labels=opc-pane,opc-history,
#   kind=ast,
#   comment=Independent session notes held in the engine store as mark_notes(subject_kind='session') with their C8 versions in mark_history: first pinned_at stays, noted moves only with the text, an empty note leaves no entry. Reads and the revisioned snapshot answer from the AppRoomHub's frozen RAM snapshot, saves write through MarkStore and wake the Hub, and no Library notes file or recovery folder is touched.,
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
        """The prefixed session id a wire session key names (cc-…, agy-…, ses_…)."""
        cls._check_key(key)
        return key[len('session:'):].partition(':')[2]

    @staticmethod
    def _entry(row):
        return {'pinned_at': row.created_at, 'note': row.text, 'noted': row.noted_at or row.updated_at}

    def _entries(self, marks):
        from engine.mark.addresses import to_wire
        return {to_wire(row.subject): self._entry(row) for row in marks.list_notes('session', include_captured=False) if row.text}

    def get(self, key):
        from engine.mark.addresses import to_wire
        native = self._native(key)
        entry = hub_mark_projection.mark_snapshot('session-notes')[1].get(to_wire('session:' + native))
        return dict(entry) if entry is not None else None

    def all(self):
        return hub_mark_projection.mark_snapshot('session-notes')[1]

    def snapshot(self, *, rev=None, uncached=False):
        """Entries, state and the Hub projection's own revision, as a marks GET needs."""
        revision, entries, _data = hub_mark_projection.mark_snapshot('session-notes')
        if not uncached and rev is not None and rev == revision:
            return {'state': 'ok', 'pins': None, 'path': '', 'detail': '', 'revision': revision, 'unchanged': True}
        return {'state': 'ok', 'pins': entries, 'path': '', 'detail': '', 'revision': revision}

    def set_note(self, key, text):
        """Legacy delegate retaining normalization and the entry-or-None return, through the common C8 saver."""
        return self.save_note(key, {'note': text})['notes'].get(key)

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
        return hub_mark_projection.hub().view_note_versions(native, subject_kind='session')
