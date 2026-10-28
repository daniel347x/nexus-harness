"""The shared uncapped pin store for the pane and the trim planner."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import oc_history_settings


_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_PIN_KEY = re.compile(r'(?:program:[A-Z0-9]{6}|session:(?:opencode:ses_[A-Za-z0-9]+'
                      r'|claude:cc-' + _UUID + r'(?:/agent-[A-Za-z0-9_-]+)?))')


# @beacon[
#   id=opc-history@SessionPins,
#   slice_labels=opc-history,opc-pane,
#   kind=ast,
#   comment=The one session/program pin store: every mutation takes the in-process lock plus an fcntl sidecar lock, re-reads fresh inside it and atomically replaces a 0600 JSON file in a 0700 folder; set merges and keeps an existing pinned_at and mark, mark sets/removes one keep mark on an existing pin only, and remove_many/restore clear or restore whole entries without overwriting a newer pin; missing or unreadable is empty, unknown schemaVersion stays readable and there is no cap or expiry.,
# ]
class SessionPins:
    """Pins -> {pinned_at: epoch seconds[, mark: 'keep']}, shared across processes.

    ``set(key, False)`` removes a whole entry; ``set(key)`` stars and, when the
    entry exists, keeps its ``pinned_at`` and every other field (a mark survives a
    repeated star). ``mark`` only touches an existing pin, so a Keep can never
    invent a star, and returns whether the pin exists. ``remove_many``/``restore``
    are the pane's atomic bulk clear and undo: a key re-starred before the undo
    keeps its newer fields. Every mutation holds ``self.lock`` and then an
    exclusive ``fcntl`` lock on a sidecar file (never the JSON file, which is
    atomically replaced) and reads fresh inside it, so CLI and pane writers never
    lose each other's stars or marks. Reads stay mtime/size cached and accept any
    ``schemaVersion``; there is no cap, expiry, gate or confirmation.
    """

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path if path is not None else oc_history_settings.load().pins_path)
        self.lock_path = self.path.with_name(self.path.name + '.lock')
        self.clock = clock
        self.lock = threading.Lock()
        self._cache, self._stamp = {}, None

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not _PIN_KEY.fullmatch(key):
            raise ValueError('a session:<session key> or program:<CORE> pin key is required')

    def _read(self):
        try:
            stat = self.path.stat()
        except OSError:
            self._cache, self._stamp = {}, None
            return self._cache
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._stamp:
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                pins = data.get('pins') if isinstance(data, dict) else None
                self._cache = {key: dict(value) for key, value in pins.items()
                               if isinstance(value, dict) and type(value.get('pinned_at')) in (int, float)} \
                    if isinstance(pins, dict) else {}
            except (OSError, ValueError):
                self._cache = {}
            self._stamp = stamp
        return self._cache

    @contextmanager
    def _sidecar(self):
        """Hold the exclusive sidecar lock; its file is never the atomically replaced JSON."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.parent.chmod(0o700)
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _write(self, pins):
        body = json.dumps({'schemaVersion': 1, 'pins': pins}, ensure_ascii=False, indent=1).encode('utf-8')
        fd, temp = tempfile.mkstemp(prefix='.session-pins-', dir=str(self.path.parent))
        try:
            with os.fdopen(fd, 'wb') as target:
                os.fchmod(target.fileno(), 0o600)
                target.write(body)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp, self.path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        self._stamp = None

    def _change(self, change):
        """One mutation: both locks, a FRESH read, then a write only if something changed."""
        with self.lock:
            with self._sidecar():
                self._stamp = None
                pins = dict(self._read())
                result, changed = change(pins)
                if changed:
                    self._write(pins)
                return result

    def get(self, key):
        with self.lock:
            value = self._read().get(key)
            return dict(value) if value is not None else None

    def all(self):
        with self.lock:
            return {key: dict(value) for key, value in self._read().items()}

    def set(self, key, pinned=True):
        """Star/unstar a contract-format pin, merging a star into the entry already there."""
        self._check_key(key)

        def change(pins):
            if pinned:
                if key in pins:  # Keep the entry's exact pinned_at, mark and any other field.
                    return True, False
                pins[key] = {'pinned_at': self.clock()}
                return True, True
            return False, pins.pop(key, None) is not None

        return self._change(change)

    def mark(self, key, value):
        """Set ('keep') or remove (None) one existing pin's mark; returns False for a missing pin."""
        self._check_key(key)
        if value not in ('keep', None):
            raise ValueError("a pin mark is 'keep' or None")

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

        return self._change(change)

    def remove_many(self, keys):
        """Remove many pins in ONE locked write; returns the removed {key: full entry} mapping."""
        keys = list(keys)
        for key in keys:
            self._check_key(key)

        def change(pins):
            removed = {}
            for key in keys:
                entry = pins.pop(key, None)
                if entry is not None:
                    removed[key] = dict(entry)
            return removed, bool(removed)

        return self._change(change)

    def restore(self, entries):
        """Merge removed entries back in ONE locked write; an existing pin keeps its newer fields.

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
