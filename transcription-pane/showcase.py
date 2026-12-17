"""Visual-only 📌 pins in the engine's mark tables, independent of ★.

Showcase writes `mark_marks(kind='showcase')` through MarkStore and never touches `SessionPins.set`/`_write`,
never creates a `kind='star'` row, and never reads stars, cards, Workflowy or program records. Every read is one
request-scoped `MarkStore` read and every write one mark transaction. The Library path and lock a caller may
still pass are accepted and ignored.
"""
from __future__ import annotations

import time

import mark_document
from oc_pins import SessionPins


# @beacon[
#   id=opc-pane@Showcase,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Visual-only 📌 pins held in the engine store as mark_marks(kind='showcase') with no retention and no star: set/unset and one promised batch write through MarkStore normalizing incoming keys to canonical engine-free wire keys so repeated sets keep pinned_at without duplicates and clears commit reliably to SQLite, while every read and the revisioned snapshot open one request-scoped MarkStore.reader() read of the store's own showcase rows and its revision counter. Never calls SessionPins.set/_write and never touches the Library showcase file.,
# ]
class Showcase:
    """Independent {schemaVersion: 1, showcase: {key: {pinned_at}}}; no retention."""

    kind = 'showcase'
    rev_kind = 'showcase'

    def __init__(self, path=None, lock_path=None, clock=time.time):
        self.path = path          # accepted from callers that still pass a Library path; never read
        self.lock_path = lock_path
        self.clock = clock

    _check_key = staticmethod(SessionPins._check_key)

    @staticmethod
    def _subject(key):
        Showcase._check_key(key)
        from engine.mark.addresses import to_canonical
        return to_canonical(key)

    @classmethod
    def _wire(cls, key):
        from engine.mark.addresses import to_wire
        return to_wire(cls._subject(key))

    @staticmethod
    def _entries(marks):
        from engine.mark.addresses import to_wire
        return {to_wire(row.subject): {'pinned_at': row.set_at} for row in marks.list_marks('showcase')}

    def get(self, key):
        subject = self._subject(key)
        with mark_document.read_marks() as marks:
            row = marks.get_mark(subject, self.kind)
        return {'pinned_at': row.set_at} if row is not None else None

    def all(self):
        with mark_document.read_marks() as marks:
            return self._entries(marks)

    def snapshot(self):
        """Entries and the store's own showcase revision, both from one request-scoped read."""
        with mark_document.read_marks() as marks:
            return {'pins': self._entries(marks), 'revision': marks.revision(self.rev_kind)}

    def _set_change(self, key, pinned):
        """The per-key mutation behind set(): applies to the in-batch pins dict, holding no lock itself."""
        wire = self._wire(key)
        def change(pins):
            if pinned:
                if wire in pins:  # A repeated pin keeps the entry it already had.
                    return True, False
                pins[wire] = {'pinned_at': float(self.clock())}
                return True, True
            entry = pins.pop(wire, None)
            return False, entry is not None
        return change

    def set(self, key, pinned=True):
        """Pin or unpin one key; no retention, so an unpin removes the mark."""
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
                wire = self._wire(key)
                prior = dict(pins[wire]) if wire in pins else None
                _, key_changed = change(pins)
                changed = changed or key_changed
                outcomes.append((key, prior, dict(pins[wire]) if wire in pins else None))
            if changed:
                marks.batch(lambda store: self._commit(store, outcomes))
            revision = marks.revision(self.rev_kind)
            entries = self._entries(marks) if changed else {key: dict(value) for key, value in pins.items()}
        return {'published': True, 'outcomes': outcomes,
                'entries': entries, 'revision': revision}

    def _commit(self, marks, outcomes):
        from engine.mark.addresses import to_canonical
        for key, prior, result in outcomes:
            subject = to_canonical(key)
            if result is None:
                if prior is not None:
                    marks.clear_mark(subject, self.kind, retain=False)
            elif prior is None:
                marks.set_mark(subject, self.kind, set_at=result['pinned_at'], preserve_set_at=False)
