"""The shared uncapped pin store for the pane and the trim planner.

Every read and write is an engine mark operation: ``SessionPins`` owns
``mark_marks(kind='star')`` and ``mark_marks(kind='keep')`` only (the W5-A
write-ownership rule, A3), never a JSON document, a lock file or ``mark_files``.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
import threading
import time

from engine.mark import MarkNotFoundError, MarkStore, addresses
from engine.store import Store


_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_PIN_KEY = re.compile(r'(?:program:[A-Z0-9]{6}|program:\[ap:[A-Z0-9]{6}\]'
                      r'|session:(?:opencode:ses_[A-Za-z0-9]+'
                      r'|claude:cc-' + _UUID + r'(?:/agent-[A-Za-z0-9_-]+)?'
                      r'|antigravity:agy-' + _UUID + r'))')


# @beacon[
#   id=opc-history@SessionPins,
#   slice_labels=opc-history,opc-pane,opc-data-map,
#   kind=ast,
#   comment=Program and session star/Keep wrapper over MarkStore (no JSON or lock files): set, mark, apply_batch, remove_many, and restore each run inside one MarkStore.batch() Store.write('mark') transaction with zero external I/O, capturing thread-local last_event_id before closing. Clear retains program entries (setting retained_keep), restar via set or restore reactivates retained_keep, Keep never invents a star, and Undo skips active stars.,
# ]
class SessionPins:
    """Pins -> {pinned_at: epoch seconds[, mark: 'keep']}, shared across processes.

    Native Neon sessions use their permanent ``antigravity:agy-UUID`` host key,
    not a native conversation ID, generation or History record.
    ``set(key, False)`` and ``remove_many`` remove active membership, retaining
    whole program entries as cleared star rows under ``retained()``. ``set(key)``
    restores that exact entry, or creates a new timestamp if never starred;
    repeated stars preserve every field. ``get``/``all`` and ``mark`` see ACTIVE
    pins only: retained metadata gives no inclusion or trim protection, and a
    Keep never invents a star. ``restore`` is atomic Undo: a currently active key
    keeps its newer fields. Every mutation runs in ``MarkStore``'s own engine
    transaction; reads fail closed with ``MarkMigrationPendingError`` until the
    one-time mark migration has run.
    """

    _retain_programs = True
    _store_name = 'stars'
    _payload = 'pins'

    def __init__(self, path=None, lock_path=None, clock=time.time, *, store=None):
        # The legacy JSON path/lock arguments are accepted and never touched: only `.path`
        # survives, as a passive attribute for callers that display where the old store was.
        self.path = Path(path) if path is not None else None
        self.lock_path = Path(lock_path) if lock_path is not None else None
        self.clock = clock
        self.lock = threading.Lock()
        self._store = store
        self._events = threading.local()

    @property
    def last_event_id(self) -> int | None:
        """This calling thread's last mutation event; another HTTP writer cannot clobber it."""
        return getattr(self._events, "last_event_id", None)

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not _PIN_KEY.fullmatch(key):
            raise ValueError('a session:<session key> or program:<CORE> pin key is required')

    @staticmethod
    def _subject(key):
        """The canonical mark subject for either accepted program spelling or a session wire key."""
        if key.startswith('program:[ap:'):
            return addresses.to_canonical('program:' + key[len('program:[ap:'):-1])
        return addresses.to_canonical(key)

    @contextmanager
    def _marks(self, read_only=False):
        """One mark store for a read or a write: the injected store, else the engine store itself."""
        if self._store is not None:
            marks = MarkStore(self._store, clock=self.clock)
            if not read_only and not marks.is_migrated() and (self.path is None or not self.path.exists()):
                marks.admit_fresh()
            yield marks
            return
        store = Store.reader() if read_only else Store.open()
        try:
            marks = MarkStore(store, clock=self.clock)
            if not read_only and not marks.is_migrated() and (self.path is None or not self.path.exists()):
                # A fresh store with no legacy mark file has nothing for the importer to move: admit it now,
                # so the first pin on a new install works. An existing legacy file keeps the gate closed.
                marks.admit_fresh()
            yield marks
        finally:
            store.close()

    @staticmethod
    def _entry(ms, subject):
        """The wire entry one subject is active as, or None: its pinned_at plus an active Keep."""
        row = ms.get_mark(subject, 'star')
        if row is None:
            return None
        entry = {'pinned_at': row.set_at}
        if ms.get_mark(subject, 'keep') is not None:
            entry['mark'] = 'keep'
        return entry

    @classmethod
    def _entries(cls, ms):
        """Every active program/session star by wire key; turn-item stars never belong to this store."""
        kept = {row.subject for row in ms.list_marks(kind='keep')}
        entries = {}
        for row in ms.list_marks(kind='star'):
            if not row.subject.startswith(('program:', 'session:')):
                continue
            entry = {'pinned_at': row.set_at}
            if row.subject in kept:
                entry['mark'] = 'keep'
            entries[addresses.to_wire(row.subject)] = entry
        return entries

    def _apply_set(self, ms, key, pinned):
        """Star or clear one key on the open store; program clears retain the whole entry."""
        subject = self._subject(key)
        if pinned:
            existing = ms.get_mark(subject, 'star', include_cleared=True)
            # A re-star restores the exact entry it had: an active star, a retained program entry, or
            # any cleared program star (cleared with no Keep, it still keeps its original timestamp).
            preserve = (existing is None or existing.cleared_at is None
                        or existing.meta.get('retained_keep') is not None
                        or subject.startswith('program:'))
            ms.set_mark(subject, 'star', preserve_set_at=preserve)
            return
        ms.clear_mark(subject, 'star', retain=subject.startswith('program:'))

    def _apply_mark(self, ms, key, value):
        """Set or remove one Keep on the open store; a missing pin answers False."""
        subject = self._subject(key)
        if value == 'keep':
            try:
                ms.set_mark(subject, 'keep')
            except MarkNotFoundError:
                return False
            return True
        if ms.get_mark(subject, 'star') is None:
            return False
        ms.clear_mark(subject, 'keep')
        return True

    def get(self, key):
        """One active pin entry, with mark 'keep' when kept; None when it is not active."""
        self._check_key(key)
        with self.lock, self._marks(read_only=True) as ms:
            return self._entry(ms, self._subject(key))

    def all(self):
        """Every active program and session star entry by wire key."""
        with self.lock, self._marks(read_only=True) as ms:
            return self._entries(ms)

    def retained(self, keys=None):
        """Cleared program star entries (all of them unless keys are named): the evidence a card
        Clear's lost reply reconciles against. Retained metadata gives no trim protection."""
        wanted = None
        if keys is not None:
            wanted = {key for key in (keys if isinstance(keys, (list, tuple, set, dict)) else [keys])
                      if isinstance(key, str)}
        with self.lock, self._marks(read_only=True) as ms:
            entries = {}
            for row in ms.list_marks(kind='star', include_cleared=True):
                if row.cleared_at is None or not row.subject.startswith('program:'):
                    continue
                wire = addresses.to_wire(row.subject)
                if wanted is not None and wire not in wanted:
                    continue
                entry = {'pinned_at': row.set_at}
                if row.meta.get('retained_keep') is True:
                    entry['mark'] = 'keep'
                entries[wire] = entry
            return entries

    # @beacon[
    #   id=opc-history@SessionPins.snapshot,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Fresh active entries and the mark revision read under the store lock, pairing entries with the revision of the same read. standing() is the same dict without the revision, for callers that already depend on that shape.,
    # ]
    def snapshot(self):
        """Entries, state and revision captured under the store lock, after a fresh read."""
        with self.lock, self._marks(read_only=True) as ms:
            return {'state': 'ok', 'pins': self._entries(ms), 'path': str(ms._store.path or ''),
                    'detail': '', 'revision': ms.revision('stars')}

    def standing(self):
        """Freshly read ★ state: R4 trusts only a fully migrated mark store."""
        shot = self.snapshot()
        shot.pop('revision', None)
        return shot

    def _set_change(self, key, pinned):
        """The per-key mutation behind set(): applies to the open store, holding no lock itself."""
        def change(ms):
            self._apply_set(ms, key, pinned)
        return change

    def set(self, key, pinned=True):
        """Star/unstar and capture this thread's commit; program off/on restores every field."""
        self._events.last_event_id = None
        self._check_key(key)
        with self.lock, self._marks() as ms:
            ms.batch(self._set_change(key, pinned))
            self._events.last_event_id = ms.last_event_id
        return bool(pinned)

    def _mark_change(self, key, value):
        """The per-key mutation behind mark(): applies to the open store, holding no lock itself."""
        def change(ms):
            return self._apply_mark(ms, key, value)
        return change

    def mark(self, key, value):
        """Set ('keep') or remove (None) one existing pin's mark; returns False for a missing pin."""
        self._events.last_event_id = None
        self._check_key(key)
        if value not in ('keep', None):
            raise ValueError("a pin mark is 'keep' or None")
        with self.lock, self._marks() as ms:
            result = ms.batch(self._mark_change(key, value))
            self._events.last_event_id = ms.last_event_id
            return result

    # @beacon[
    #   id=opc-history@SessionPins.apply_batch,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Runs multi-key star, restar, and Keep callbacks (used by V1 StarsKind POST /api/marks/stars) inside ONE outer MarkStore.batch() Store.write('mark') transaction with zero external I/O; after commit, captures thread-local last_event_id and returns per-key prior/result outcomes, active entries, and stars revision.,
    # ]
    def apply_batch(self, changes):
        """One transaction for every per-key change; answers each key's entry as read (prior) and as
        the batch left it (result), the document's active entries and its revision."""
        self._events.last_event_id = None
        changes = list(changes)
        for key, _ in changes:
            self._check_key(key)
        with self.lock, self._marks() as ms:
            def batch(store):
                outcomes = []
                for key, change in changes:
                    subject = self._subject(key)
                    prior = self._entry(store, subject)
                    change(store)
                    outcomes.append((key, prior, self._entry(store, subject)))
                return outcomes

            outcomes = ms.batch(batch)
            self._events.last_event_id = ms.last_event_id
            return {'published': True, 'outcomes': outcomes, 'entries': self._entries(ms),
                    'revision': ms.revision('stars')}

    def remove_many(self, keys):
        """Clear in ONE transaction, remembering whole program entries; return the removed entries."""
        self._events.last_event_id = None
        keys = list(keys)
        for key in keys:
            self._check_key(key)
        removed = {}
        with self.lock, self._marks() as ms:
            def batch(store):
                for key in keys:
                    subject = self._subject(key)
                    entry = self._entry(store, subject)
                    if entry is None:
                        continue
                    store.clear_mark(subject, 'star', retain=subject.startswith('program:'))
                    removed[key] = entry

            ms.batch(batch)
            self._events.last_event_id = ms.last_event_id
        return removed

    # @beacon[
    #   id=opc-history@SessionPins.restore,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Multi-program and session Undo in ONE outer MarkStore.batch() Store.write('mark') transaction (called by POST /api/program-cards/restore): skips keys with an active star, calls set_mark(star, set_at=pinned_at, preserve_set_at=False) (which still restores retained_keep if present), and calls set_mark(keep) when entry.mark=='keep'.,
    # ]
    def restore(self, entries):
        """Undo in ONE transaction; an active pin keeps its newer fields.

        Returns the {key: entry} mapping actually restored: a key starred again before
        the undo is left exactly as it now is, so nothing newer is overwritten.
        """
        self._events.last_event_id = None
        if not isinstance(entries, dict):
            raise ValueError('restore needs a {pin key: {pinned_at, ...}} mapping')
        prepared = {}
        for key, entry in entries.items():
            self._check_key(key)
            if not isinstance(entry, dict) or type(entry.get('pinned_at')) not in (int, float):
                raise ValueError('a restored pin needs a {pinned_at: epoch seconds} entry')
            prepared[key] = dict(entry)
        restored = {}
        with self.lock, self._marks() as ms:
            def batch(store):
                for key, entry in prepared.items():
                    subject = self._subject(key)
                    if store.get_mark(subject, 'star') is not None:
                        continue
                    store.set_mark(subject, 'star', set_at=entry['pinned_at'], preserve_set_at=False)
                    if entry.get('mark') == 'keep':
                        store.set_mark(subject, 'keep')
                    restored[key] = dict(entry)

            ms.batch(batch)
            self._events.last_event_id = ms.last_event_id
        return restored


# @beacon[
#   id=opc-pins@star_new_program,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Best-effort program-birth star in SessionPins (no server); keep an existing pin's timestamp, print one success or warning line, and never open the store on a dry run. Birth-only admission belongs to oc_quick and oc_launch, never to pin presence.,
# ]
def star_new_program(program: str, *, dry_run: bool = False) -> None:
    """Star only a caller-proved birth; absence of a pin never proves a birth.

    oc_quick calls once when it assigns the new root's AP-ID; oc_launch claims
    a full program's first reservation before calling. A store failure must not
    stop either launch. Dry runs may use the not-yet-allocated root placeholder.
    """
    if dry_run:
        print(f"★ would star {program} (Favorite programs)", flush=True)
        return
    try:
        match = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', program)
        if not match:
            raise ValueError('the program root needs a 6-character AP-ID core')
        pins = SessionPins()
        key = f'program:{match[1]}'
        if pins.get(key) is not None:
            print(f"★ already starred {program} (Favorite programs)", flush=True)
            return
        pins.set(key)
    except Exception as error:  # A favorite is useful, never a launch prerequisite.
        reason = ' '.join(str(error).splitlines()) or type(error).__name__
        print(f"⚠️ program {program} was not starred: {type(error).__name__}: {reason}", flush=True)
        return
    print(f"★ starred {program} (Favorite programs)", flush=True)
