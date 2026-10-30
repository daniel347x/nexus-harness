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
#   comment=The one star store: active pins alone reach readers; program unstar/Clear retain the whole entry in the same JSON document and restar restores it exactly. Every mutation keeps both locks and a fresh read plus atomic 0600 replace; Keep never invents a star and Undo never overwrites an active entry. Session pins and opted-out subclasses still delete outright; no cap or expiry.,
# ]
class SessionPins:
    """Pins -> {pinned_at: epoch seconds[, mark: 'keep']}, shared across processes.

    ``set(key, False)`` and ``remove_many`` remove active membership, retaining
    whole program entries under ``retained`` in this same file. ``set(key)``
    restores that exact entry, or creates a new timestamp if never starred;
    repeated stars preserve every field. Session pins still delete outright;
    stores with another payload (Showcase) opt out of retention. ``get``/``all``
    and ``mark`` see ACTIVE pins only: retained metadata gives no inclusion or
    trim protection, and a Keep never invents a star. ``restore`` is atomic Undo:
    a currently active key keeps its newer fields. Every mutation holds ``self.lock`` and then an
    exclusive ``fcntl`` lock on a sidecar file (never the JSON file, which is
    atomically replaced) and reads fresh inside it, so CLI and pane writers never
    lose each other's stars or marks. Reads stay mtime/size cached and accept any
    ``schemaVersion``; there is no cap, expiry, gate or confirmation.
    """

    _retain_programs = True

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path if path is not None else oc_history_settings.load().pins_path)
        self.lock_path = self.path.with_name(self.path.name + '.lock')
        self.clock = clock
        self.lock = threading.Lock()
        self._cache, self._retained, self._stamp = {}, {}, None

    @staticmethod
    def _check_key(key):
        if not isinstance(key, str) or not _PIN_KEY.fullmatch(key):
            raise ValueError('a session:<session key> or program:<CORE> pin key is required')

    def _read(self):
        try:
            stat = self.path.stat()
        except OSError:
            self._cache, self._retained, self._stamp = {}, {}, None
            return self._cache
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp != self._stamp:
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                pins = data.get('pins') if isinstance(data, dict) else None
                self._cache = {key: dict(value) for key, value in pins.items()
                               if isinstance(value, dict) and type(value.get('pinned_at')) in (int, float)} \
                    if isinstance(pins, dict) else {}
                retained = data.get('retained') if isinstance(data, dict) else None
                self._retained = {key: dict(value) for key, value in retained.items()
                                  if key.startswith('program:') and _PIN_KEY.fullmatch(key)
                                  and key not in self._cache and isinstance(value, dict)
                                  and type(value.get('pinned_at')) in (int, float)} \
                    if isinstance(retained, dict) and self._retain_programs else {}
            except (OSError, ValueError):
                self._cache, self._retained = {}, {}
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
        data = {'schemaVersion': 1, 'pins': pins}
        if self._retained:
            data['retained'] = self._retained
        body = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')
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
        """Star/unstar; program off/on restores every field, session off still deletes."""
        self._check_key(key)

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
