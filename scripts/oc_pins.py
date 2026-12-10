"""The shared uncapped pin store for the pane and the trim planner."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import threading
import time

import mark_files
import oc_history_settings


_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_PIN_KEY = re.compile(r'(?:program:[A-Z0-9]{6}|session:(?:opencode:ses_[A-Za-z0-9]+'
                      r'|claude:cc-' + _UUID + r'(?:/agent-[A-Za-z0-9_-]+)?'
                      r'|antigravity:agy-' + _UUID + r'))')


# @beacon[
#   id=opc-history@SessionPins,
#   slice_labels=opc-history,opc-pane,opc-data-map,
#   kind=ast,
#   comment=The one Library star store accepts existing program and session keys including exact Antigravity host execution keys, without History ingestion. Its WSL lock and strict mutations preserve damaged documents before replacement and propagate copy failures; lineage and retained entries survive verified publication. Active pins alone reach readers; Clear/restar retains exact entries, Keep never invents a star, and Undo never overwrites an active entry. Showcase/Bookmarks opt out of retention; SessionNotes keeps whole entries on read. apply_batch retains one lock/read, ordered changes and one publication with exact prior/result entries; a failed publication is uncertain, never a partial commit. A no-effect batch over a damaged document answers read_failure.,
# ]
class SessionPins:
    """Pins -> {pinned_at: epoch seconds[, mark: 'keep']}, shared across processes.

    Native Neon sessions use their permanent ``antigravity:agy-UUID`` host key,
    not a native conversation ID, generation or History record.
    ``set(key, False)`` and ``remove_many`` remove active membership, retaining
    whole program entries under ``retained`` in this same file. ``set(key)``
    restores that exact entry, or creates a new timestamp if never starred;
    repeated stars preserve every field. Session pins still delete outright;
    Showcase and Bookmarks opt out of retention; SessionNotes keeps whole entries
    on read and holds no program keys. ``get``/``all``
    and ``mark`` see ACTIVE pins only: retained metadata gives no inclusion or
    trim protection, and a Keep never invents a star. ``restore`` is atomic Undo:
    a currently active key keeps its newer fields. ``apply_batch`` is the marks
    layer's one promised batch over the same locks. Every mutation holds ``self.lock`` and then an
    exclusive flock in WSL (never beside the Library file, which is atomically
    replaced and read back) and reads strictly inside it. I/O errors fail the
    mutation; malformed or non-object JSON is verified aside before starting empty. A no-effect
    ``apply_batch`` on that damaged document answers ``read_failure`` instead of confirming the empty copy.
    The cut-over's lineage is carried unchanged. Display reads stay mtime/size cached and accept any
    ``schemaVersion``; there is no cap, expiry, gate or confirmation.
    """

    _retain_programs = True
    _store_name = 'stars'
    _payload = 'pins'

    def __init__(self, path=None, lock_path=None, clock=time.time):
        settings = oc_history_settings.load() if path is None or lock_path is None else None
        self.path = Path(path if path is not None else settings.mark_path(self._store_name))
        self.lock_path = Path(lock_path if lock_path is not None else settings.mark_lock(self._store_name))
        self.clock = clock
        self.lock = threading.Lock()
        self._cache, self._retained, self._stamp = {}, {}, None
        self._lineage = {}
        self._state, self._detail = 'absent', ''

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not _PIN_KEY.fullmatch(key):
            raise ValueError('a session:<session key> or program:<CORE> pin key is required')

    def _read(self, strict=False):
        """Cached display read, or a strict fresh read requiring verified preservation of damaged roots."""
        try:
            stat = self.path.stat()
        except OSError as error:
            self._cache, self._retained, self._stamp = {}, {}, None
            self._lineage = {}
            self._state = 'absent' if isinstance(error, FileNotFoundError) else 'unreadable'
            self._detail = '' if self._state == 'absent' else str(error)
            if strict and self._state == 'unreadable':
                raise
            return self._cache
        stamp = (stat.st_mtime_ns, stat.st_size)
        if strict or stamp != self._stamp:
            state, data, error = mark_files.read_document(self.path)
            if strict and state == 'unreadable':
                raise error
            parsed = state == 'ok' and isinstance(data, dict)
            if strict and state != 'absent' and not parsed:
                mark_files.preserve_unreadable(self.path)
            document = data if parsed else {}
            pins = document.get(self._payload)
            self._cache = {key: (dict(value) if self._retain_programs else {'pinned_at': value['pinned_at']})
                           for key, value in pins.items()
                           if isinstance(value, dict) and type(value.get('pinned_at')) in (int, float)} \
                if isinstance(pins, dict) else {}
            retained = document.get('retained')
            self._retained = {key: dict(value) for key, value in retained.items()
                              if key.startswith('program:') and _PIN_KEY.fullmatch(key)
                              and key not in self._cache and isinstance(value, dict)
                              and type(value.get('pinned_at')) in (int, float)} \
                if isinstance(retained, dict) and self._retain_programs else {}
            self._lineage = {'lineage': document['lineage']} if self._retain_programs and 'lineage' in document else {}
            lineage = document.get('lineage')
            lineaged = (isinstance(lineage, dict) and isinstance(lineage.get('from'), str)
                        and bool(lineage['from']) and type(lineage.get('at')) in (int, float))
            self._state = ('ok' if lineaged else 'no-lineage') if parsed else ('absent' if state == 'absent' else 'unreadable')
            self._detail = str(error) if error else ('' if parsed or state == 'absent' else 'expected a JSON object')
            self._stamp = stamp
        return self._cache

    @contextmanager
    def _sidecar(self):
        """Hold only the WSL sidecar; never create or chmod the Library folder here."""
        with mark_files.locked(self.lock_path):
            yield

    def _write(self, pins):
        data = {'schemaVersion': 1, self._payload: pins, **self._lineage}
        if self._retained:
            data['retained'] = self._retained
        body = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')
        mark_files.publish(self.path, body)
        self._stamp = None

    def _change(self, change):
        """One mutation: both locks, a strict fresh read, then publish only a change."""
        with self.lock:
            with self._sidecar():
                self._stamp = None
                pins = dict(self._read(strict=True))
                result, changed = change(pins)
                if changed:
                    self._write(pins)
                return result

    def _witness(self):
        """The file's change witness (mtime_ns-size; '0' while it cannot be looked at)."""
        try:
            stat = self.path.stat()
        except OSError:
            return '0'
        return f'{stat.st_mtime_ns}-{stat.st_size}'

    # @beacon[
    #   id=opc-history@SessionPins.apply_batch,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=The marks layer's one promised batch over the star store's existing thread lock and WSL flock: one strict fresh read, each per-key change (from _set_change/_mark_change) applied in order to the same in-batch document, one publication, and the reply — per-key prior and result entries, the active entries and the change witness — captured while the locks still hold. A failed publication answers published=False with the priors: never a partial commit; whether the file was replaced stays unknown, and the marks route reports that unconfirmed save as a failure unless a fresh read proves the keys committed. A no-effect batch over a damaged document answers read_failure with the strict read's detail and publishes nothing, so the route can say the store cannot be read, as a GET does, instead of confirming an empty list.,
    # ]
    def apply_batch(self, changes):
        """One promised batch (the marks layer's set): both locks and one strict fresh read, each
        per-key change applied in order to that same in-batch document, one publication when any
        of them changed. Answers each key's entry as it was read (prior) and as the batch left it
        (result), the document's active entries and its change witness, captured while the locks
        still hold. A failed publication answers published=False with the prior values: the
        document was never half-applied, and whether it was replaced whole stays honestly unknown.
        The marks route reports that as 502 unconfirmed unless a fresh read proves the keys committed.
        A no-effect batch over a damaged document (the strict read's unreadable state) answers
        read_failure with that read's detail and publishes nothing: not a confirmed empty list,
        and not a failed publication. A change on that document still preserves, then publishes."""
        with self.lock:
            with self._sidecar():
                self._stamp = None
                pins = dict(self._read(strict=True))
                outcomes, changed = [], False
                for key, change in changes:
                    prior = dict(pins[key]) if key in pins else None
                    _, key_changed = change(pins)
                    changed = changed or key_changed
                    outcomes.append((key, prior, dict(pins[key]) if key in pins else None))
                if changed:
                    try:
                        self._write(pins)
                    except OSError as error:
                        return {'published': False, 'error': f'{type(error).__name__}: {error}',
                                'outcomes': outcomes}
                elif self._state == 'unreadable':
                    # No change on a damaged document: not a confirmed empty list, and not a failed publication.
                    return {'read_failure': self._detail or 'expected a JSON object'}
                return {'published': True, 'outcomes': outcomes,
                        'entries': {key: dict(value) for key, value in pins.items()},
                        'revision': self._witness()}

    def get(self, key):
        with self.lock:
            value = self._read().get(key)
            return dict(value) if value is not None else None

    def all(self):
        with self.lock:
            return {key: dict(value) for key, value in self._read().items()}

    def retained(self, keys):
        """Whole retained entries of these keys that are not active: the evidence a card Clear's
        lost reply reconciles against (an earlier clear or unstar made them inactive). A display
        read; the no-retention stores answer nothing."""
        with self.lock:
            pins = self._read()
            return {key: dict(self._retained[key]) for key in keys
                    if key not in pins and key in self._retained}

    # @beacon[
    #   id=opc-history@SessionPins.snapshot,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Fresh entries and the change witness captured under the store lock, after the cache is dropped. A marks GET uses this revision with these entries, so a concurrent write cannot pair newer entries with the stamp from before it. standing() is the same read without the witness, for callers that already depend on that dict.,
    # ]
    def snapshot(self):
        """Entries, state and change witness captured under the store lock, after a fresh read."""
        with self.lock:
            self._stamp = None
            pins = {key: dict(value) for key, value in self._read().items()}
            return {'state': self._state, 'pins': pins, 'path': str(self.path), 'detail': self._detail,
                    'revision': self._witness()}

    def standing(self):
        """Freshly stat/read the ★ store: R4 trusts only a parsed document with lineage."""
        shot = self.snapshot()
        shot.pop('revision', None)
        return shot

    def _set_change(self, key, pinned):
        """The per-key mutation behind set(): applies to the in-batch pins, holding no lock itself."""
        def change(pins):
            if pinned:
                if key in pins:  # Keep the entry's exact pinned_at, mark and any other field.
                    return True, False
                entry = self._retained.pop(key, None) if self._retain_programs else None
                pins[key] = entry if entry is not None else {'pinned_at': self.clock()}
                return True, True
            entry = pins.pop(key, None)
            if entry is not None and self._retain_programs and key.startswith('program:'):
                self._retained[key] = dict(entry)
            return False, entry is not None

        return change

    def set(self, key, pinned=True):
        """Star/unstar; program off/on restores every field, session off still deletes."""
        self._check_key(key)
        return self._change(self._set_change(key, pinned))

    def _mark_change(self, key, value):
        """The per-key mutation behind mark(): applies to the in-batch pins, holding no lock itself."""
        def change(pins):
            entry = pins.get(key)
            if entry is None:  # A Keep never invents a star.
                return False, False
            if value is None:
                if 'mark' not in entry:
                    return True, False
                updated = dict(entry)
                updated.pop('mark')
            else:
                if entry.get('mark') == value:
                    return True, False
                updated = dict(entry)
                updated['mark'] = value
            pins[key] = updated
            return True, True

        return change

    def mark(self, key, value):
        """Set ('keep') or remove (None) one existing pin's mark; returns False for a missing pin."""
        self._check_key(key)
        if value not in ('keep', None):
            raise ValueError("a pin mark is 'keep' or None")

        return self._change(self._mark_change(key, value))

    def remove_many(self, keys):
        """Clear in ONE locked write, remembering program entries; return full removed entries."""
        keys = list(keys)
        for key in keys:
            self._check_key(key)

        def change(pins):
            removed = {}
            for key in keys:
                entry = pins.pop(key, None)
                if entry is not None:
                    removed[key] = dict(entry)
                    if self._retain_programs and key.startswith('program:'):
                        self._retained[key] = dict(entry)
            return removed, bool(removed)

        return self._change(change)

    def restore(self, entries):
        """Undo in ONE locked write, retiring retained copies; an active pin keeps its newer fields.

        Returns the {key: entry} mapping actually restored: a key starred again before
        the undo is left exactly as it now is, so nothing newer is overwritten.
        """
        if not isinstance(entries, dict):
            raise ValueError('restore needs a {pin key: {pinned_at, ...}} mapping')
        prepared = {}
        for key, entry in entries.items():
            self._check_key(key)
            if not isinstance(entry, dict) or type(entry.get('pinned_at')) not in (int, float):
                raise ValueError('a restored pin needs a {pinned_at: epoch seconds} entry')
            prepared[key] = dict(entry)

        def change(pins):
            restored = {}
            for key, entry in prepared.items():
                if key in pins:
                    continue
                pins[key] = dict(entry)  # The exact pinned_at and every other field.
                self._retained.pop(key, None)
                restored[key] = dict(entry)
            return restored, bool(restored)

        return self._change(change)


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
