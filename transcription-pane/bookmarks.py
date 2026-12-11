"""The 🔖 program-only store, held in the engine's mark tables; routes and readers belong to U5.

Bookmarks writes `mark_marks(kind='bookmark')` through MarkStore and never touches `SessionPins.set`/`_write`,
never creates a `kind='star'` row, and never reads stars, cards, Workflowy or program records. The Library
path and lock a caller may still pass are accepted and ignored.
"""
from __future__ import annotations

import re
import time

import mark_document


# @beacon[
#   id=bookmarks@Bookmarks,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Independent program-only 🔖 marks held in the engine store as mark_marks(kind='bookmark') with no retention and no star: set/unset, one promised batch and a revisioned snapshot go straight through MarkStore. Never calls SessionPins.set/_write and never touches the Library bookmarks file.,
# ]
class Bookmarks:
    """{schemaVersion: 1, bookmarks: {program:CORE: {pinned_at}}}, with no retention."""

    kind = 'bookmark'
    rev_kind = 'bookmarks'

    def __init__(self, path=None, lock_path=None, clock=time.time):
        self.path = path          # accepted from callers that still pass a Library path; never read
        self.lock_path = lock_path
        self.clock = clock

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not re.fullmatch(r'program:[A-Z0-9]{6}', key):
            raise ValueError('a program:<CORE> bookmark key is required')

    @staticmethod
    def _subject(key):
        Bookmarks._check_key(key)
        from engine.mark.addresses import to_canonical
        return to_canonical(key)

    @staticmethod
    def _entries(marks):
        from engine.mark.addresses import to_wire
        return {to_wire(row.subject): {'pinned_at': row.set_at} for row in marks.list_marks('bookmark')}

    def get(self, key):
        self._check_key(key)
        subject = self._subject(key)
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            row = marks.get_mark(subject, self.kind)
        return {'pinned_at': row.set_at} if row is not None else None

    def all(self):
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            return self._entries(marks)

    def snapshot(self, *, rev=None, uncached=False):
        """Entries, state and the store's own revision captured in one read, as a marks GET needs."""
        with mark_document.open_marks(self.clock, read_only=True) as marks:
            revision = marks.revision(self.rev_kind)
            if not uncached and rev is not None and rev == revision:
                return {'state': 'ok', 'pins': None, 'path': '', 'detail': '', 'revision': revision, 'unchanged': True}
            return {'state': 'ok', 'pins': self._entries(marks), 'path': '', 'detail': '',
                    'revision': revision}

    def _set_change(self, key, pinned):
        """The per-key mutation behind set(): applies to the in-batch pins dict, holding no lock itself."""
        def change(pins):
            if pinned:
                if key in pins:  # A repeated bookmark keeps the entry it already had.
                    return True, False
                pins[key] = {'pinned_at': self.clock()}
                return True, True
            entry = pins.pop(key, None)
            return False, entry is not None
        return change

    def set(self, key, pinned=True):
        """Bookmark or remove one program; no retention, so an unset removes the mark."""
        subject = self._subject(key)
        with mark_document.open_marks(self.clock) as marks:
            if pinned:
                marks.set_mark(subject, self.kind, preserve_set_at=False)
            else:
                marks.clear_mark(subject, self.kind, retain=False)
        return bool(pinned)

    def apply_batch(self, changes):
        """One promised batch: each change on one read, all committed in ONE mark transaction."""
        with mark_document.open_marks(self.clock) as marks:
            pins = {key: dict(value) for key, value in self._entries(marks).items()}
            outcomes, changed = [], False
            for key, change in changes:
                prior = dict(pins[key]) if key in pins else None
                _, key_changed = change(pins)
                changed = changed or key_changed
                outcomes.append((key, prior, dict(pins[key]) if key in pins else None))
            if changed:
                marks.batch(lambda store: self._commit(store, outcomes))
            revision = marks.revision(self.rev_kind)
        return {'published': True, 'outcomes': outcomes,
                'entries': {key: dict(value) for key, value in pins.items()}, 'revision': revision}

    def _commit(self, marks, outcomes):
        from engine.mark.addresses import to_canonical
        for key, prior, result in outcomes:
            subject = to_canonical(key)
            if result is None:
                if prior is not None:
                    marks.clear_mark(subject, self.kind, retain=False)
            elif prior is None:
                marks.set_mark(subject, self.kind, set_at=result['pinned_at'], preserve_set_at=False)
